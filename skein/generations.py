"""Staged graph generations + pointer publish + incremental updates (S-007).

Roadmap: \u00a75.3 steps 6-15 (reconciliation, retraction, bounded recompute,
staged generation, atomic pointer publish, rollback), \u00a75.4 generation
record + graph delta, \u00a719 S-007 verification: "Safe rollback" + Phase 3
exit gates (previous graph survives a failed build; delta quality measured).

Pure Python + stdlib (json/os/uuid) plus the already-used numpy, via the
pure stage helpers. No DB server, no network, no new dependencies. Live
services are never touched by this module.

Layout under a caller-supplied store directory:
    generations/<generation-id>.json   one immutable-snapshot record each
    current.json                       the published-generation pointer,
                                       switched atomically (temp+os.replace)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

import numpy as np

from skein.core import _cooccurrence_chunks_per_edge, _merge_vocabulary, _normalize_name, _sanitize_entity
from skein.stages import (Chunk, EdgesOutput, EmbeddingsOutput, GraphSnapshot,
                          MentionsOutput, PredicatesOutput, VocabularyOutput,
                          assemble_graph, stage_embeddings, stage_edges,
                          stage_mentions, stage_predicates, stage_vocabulary,
                          validate_graph_snapshot)

__all__ = ["GenerationStore", "diff_generations", "build_per_doc_contributions",
           "incremental_snapshot", "snapshot_from_contributions"]

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()

def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)

def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex[:8])
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        dfd = os.open(str(path.parent), os.O_RDONLY)
        try: os.fsync(dfd)
        finally: os.close(dfd)
    except OSError:
        pass

def _snapshot_from_dict(d: Mapping) -> GraphSnapshot:
    return GraphSnapshot(
        entities=[{"name": e["name"], "kind": e["kind"], "mentions": int(e["mentions"])} for e in d.get("entities", [])],
        entity_chunks={str(k): [int(x) for x in v] for k, v in (d.get("entity_chunks") or {}).items()},
        relations=[{"subject": r["subject"], "predicate": r["predicate"], "object": r["object"],
                    "sim": float(r["sim"]), "evidence": [int(x) for x in r["evidence"]]} for r in d.get("relations", [])])

# ---------------------------------------------------------------------------
# Generation store
# ---------------------------------------------------------------------------

_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")

class GenerationStore:
    """File-backed staged generations with an atomic published pointer."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._gen_dir = self.root / "generations"
        self._gen_dir.mkdir(parents=True, exist_ok=True)
        self._pointer = self.root / "current.json"

    # -- internals --
    def _path(self, gid: str) -> Path:
        if not _ID_RE.match(str(gid)):
            raise ValueError(f"invalid generation id: {gid!r}")
        return self._gen_dir / f"{gid}.json"
    def _load(self, gid: str) -> dict:
        p = self._path(gid)
        if not p.exists():
            raise ValueError(f"unknown generation: {gid!r}")
        return json.loads(p.read_text(encoding="utf-8"))
    def _save(self, record: dict) -> None:
        _atomic_write(self._path(record["id"]), _canonical(record))
    @staticmethod
    def _meta(record: dict) -> dict:
        return {k: v for k, v in record.items() if k != "snapshot"}

    # -- staging --
    def stage(self, snapshot: GraphSnapshot, *, parent_id: Any = None,
              manifest_fingerprint: str = "", model_versions: Mapping | None = None,
              config: Mapping | None = None) -> dict:
        """Persist a new staged generation. NEVER touches the pointer."""
        if not isinstance(snapshot, GraphSnapshot):
            raise ValueError("GraphSnapshot required")
        snap_hash = snapshot.content_hash()
        gid = f"gen-{snap_hash[:10]}-{uuid.uuid4().hex[:8]}"
        record = {
            "id": gid, "parent": parent_id,
            "manifest_fingerprint": str(manifest_fingerprint or ""),
            "model_versions": dict(model_versions or {}),
            "config": dict(config or {}),
            "status": "staged", "created_at": _now(), "published_at": None,
            "validated": False, "snapshot_hash": snap_hash,
            "snapshot": snapshot.to_dict(),
        }
        self._save(record)
        return self._meta(record)

    # -- reading --
    def get_record(self, gid: str) -> dict:
        return self._meta(self._load(gid))
    def get(self, gid: str) -> GraphSnapshot:
        return _snapshot_from_dict(self._load(gid)["snapshot"])
    def list_ids(self) -> list[str]:
        return sorted(p.stem for p in self._gen_dir.glob("*.json"))
    def current_id(self) -> str | None:
        if not self._pointer.exists():
            return None
        try:
            data = json.loads(self._pointer.read_text(encoding="utf-8"))
            return data.get("generation_id")
        except Exception:
            return None
    def current(self) -> GraphSnapshot | None:
        gid = self.current_id()
        return None if gid is None else self.get(gid)
    def current_record(self) -> dict | None:
        gid = self.current_id()
        return None if gid is None else self.get_record(gid)

    # -- validation / quality report --
    def validate_generation(self, gid: str) -> dict:
        record = self._load(gid)
        snap = _snapshot_from_dict(record["snapshot"])
        errors: list[str] = []
        actual_hash = snap.content_hash()
        if actual_hash != record.get("snapshot_hash"):
            errors.append("snapshot hash mismatch")
        names = {e["name"] for e in snap.entities if isinstance(e, dict) and "name" in e}
        orphan = 0; dangling = 0; n_evidence = 0
        for r in snap.relations:
            n_evidence += len(r.get("evidence") or [])
            if r.get("subject") not in names or r.get("object") not in names:
                orphan += 1; continue
            ev = list(r.get("evidence") or [])
            inter = set(snap.entity_chunks.get(r["subject"], [])) & set(snap.entity_chunks.get(r["object"], []))
            if not ev or not set(ev) <= inter:
                dangling += 1
        try:
            validate_graph_snapshot(snap)
        except Exception as exc:
            errors.append(f"snapshot invariants: {exc}")
        report = {
            "generation_id": gid, "valid": not errors and orphan == 0,
            "errors": errors, "snapshot_hash": actual_hash,
            "stored_hash": record.get("snapshot_hash"),
            "n_entities": len(snap.entities), "n_relations": len(snap.relations),
            "n_evidence_links": n_evidence, "orphan_relations": orphan,
            "dangling_evidence": dangling,
        }
        record["validated"] = bool(report["valid"])
        record["last_validation"] = report
        self._save(record)
        return report

    # -- publish / rollback --
    def _switch_pointer(self, gid: str) -> None:
        prev = self.current_id()
        if prev is not None and prev != gid:
            try:
                old = self._load(prev)
                if old.get("status") == "published":
                    old["status"] = "superseded"; self._save(old)
            except ValueError:
                pass
        record = self._load(gid)
        record["status"] = "published"
        if not record.get("published_at"):
            record["published_at"] = _now()
        self._save(record)
        _atomic_write(self._pointer, _canonical({"generation_id": gid}))

    def publish(self, gid: str) -> dict:
        """Atomically publish a generation; refuses an invalid one."""
        report = self.validate_generation(gid)
        if not report["valid"]:
            raise ValueError(f"refusing to publish invalid generation {gid}: {report['errors']}")
        self._switch_pointer(gid)
        return self.get_record(gid)

    def rollback(self, to_id: str | None = None) -> dict:
        """Atomically move the pointer back to a prior valid generation."""
        cur = self.current_id()
        if cur is None:
            raise ValueError("no published generation to roll back from")
        target = to_id if to_id is not None else self._load(cur).get("parent")
        if target is None:
            raise ValueError("no prior generation to roll back to")
        trec = self._load(target)  # ValueError if unknown
        if not trec.get("published_at") and not trec.get("validated"):
            raise ValueError("rollback target was never published or validated")
        report = self.validate_generation(target)
        if not report["valid"]:
            raise ValueError(f"rollback target is invalid: {report['errors']}")
        self._switch_pointer(target)
        return self.get_record(target)

# ---------------------------------------------------------------------------
# Graph delta + quality summary (roadmap \u00a75.4)
# ---------------------------------------------------------------------------

def _quality(snap: GraphSnapshot) -> dict:
    n_rel = len(snap.relations)
    total_ev = sum(len(r["evidence"]) for r in snap.relations)
    return {
        "n_entities": len(snap.entities), "n_relations": n_rel,
        "relations_with_evidence": sum(1 for r in snap.relations if r["evidence"]),
        "total_evidence_links": total_ev,
        "mean_evidence_per_relation": (total_ev / n_rel) if n_rel else 0.0,
        "evidence_coverage": (sum(1 for r in snap.relations if r["evidence"]) / n_rel) if n_rel else 0.0,
    }

def diff_generations(old: GraphSnapshot, new: GraphSnapshot) -> dict:
    """Structural delta between two snapshots, with reasons + quality."""
    old_e = {e["name"]: e for e in old.entities}; new_e = {e["name"]: e for e in new.entities}
    e_added = sorted(set(new_e) - set(old_e)); e_removed = sorted(set(old_e) - set(new_e))
    e_modified = []
    for name in sorted(set(old_e) & set(new_e)):
        a, b = old_e[name], new_e[name]
        if a["kind"] != b["kind"] or a["mentions"] != b["mentions"] or list(old.entity_chunks.get(name, [])) != list(new.entity_chunks.get(name, [])):
            e_modified.append({"name": name, "old": dict(a), "new": dict(b),
                               "old_chunks": list(old.entity_chunks.get(name, [])),
                               "new_chunks": list(new.entity_chunks.get(name, []))})
    def _rkey(r): return (r["subject"], r["predicate"], r["object"])
    old_r = {_rkey(r): r for r in old.relations}; new_r = {_rkey(r): r for r in new.relations}
    r_added = [dict(new_r[k]) for k in sorted(set(new_r) - set(old_r))]
    r_removed = [dict(old_r[k]) for k in sorted(set(old_r) - set(new_r))]
    r_modified = []
    for k in sorted(set(old_r) & set(new_r)):
        a, b = old_r[k], new_r[k]
        if float(a["sim"]) != float(b["sim"]) or list(a["evidence"]) != list(b["evidence"]):
            r_modified.append({"triple": list(k), "old": dict(a), "new": dict(b)})
    qo, qn = _quality(old), _quality(new)
    return {
        "entities_added": e_added, "entities_removed": e_removed, "entities_modified": e_modified,
        "relations_added": r_added, "relations_removed": r_removed, "relations_modified": r_modified,
        "counts": {"entities_added": len(e_added), "entities_removed": len(e_removed),
                   "entities_modified": len(e_modified), "relations_added": len(r_added),
                   "relations_removed": len(r_removed), "relations_modified": len(r_modified)},
        "quality": {"old": qo, "new": qn,
                    "mean_evidence_per_relation_delta": qn["mean_evidence_per_relation"] - qo["mean_evidence_per_relation"],
                    "evidence_coverage_delta": qn["evidence_coverage"] - qo["evidence_coverage"]},
    }

# ---------------------------------------------------------------------------
# Per-document contributions + reconciliation (roadmap \u00a75.3 steps 6-9)
# ---------------------------------------------------------------------------
# A per-document contribution record is a plain dict:
#   {"entities": [sanitized entity dicts extracted from this doc],
#    "mentions": {normalized entity key -> sorted chunk ids in this doc},
#    "chunk_embeddings": {chunk id -> embedding vector},
#    "chunk_texts": {chunk id -> text}, "chunk_ids": [chunk ids]}
# Retraction is reference counting over these records: an entity/relation
# survives iff at least one remaining document still supports it.

def _norm_contrib(raw: Any) -> dict:
    raw = raw or {}
    entities: list[dict] = []
    vocab: dict = {}
    _merge_vocabulary(vocab, list(raw.get("entities") or []))
    entities = list(vocab.values())
    mentions = {}
    for k, v in (raw.get("mentions") or {}).items():
        mentions[_normalize_name(str(k))] = sorted({int(x) for x in v})
    cemb = {}
    for k, v in (raw.get("chunk_embeddings") or {}).items():
        cemb[int(k)] = [float(x) for x in v]
    ctext = {int(k): str(v) for k, v in (raw.get("chunk_texts") or {}).items()}
    cids = sorted({int(x) for x in (raw.get("chunk_ids") or list(ctext) or list(cemb))})
    return {"entities": entities, "mentions": mentions, "chunk_embeddings": cemb,
            "chunk_texts": ctext, "chunk_ids": cids}

def build_per_doc_contributions(documents, chunks, extractor) -> dict:
    """Build per-doc contribution records for a corpus.

    Mentions are computed against the GLOBAL vocabulary (the same
    patterns the full pipeline uses) restricted to each document's own
    chunks (``Document.chunk_ids``; a document with no chunk_ids owns
    every chunk). Chunk ownership must partition the corpus for exact
    retraction accounting.
    """
    from skein.stages import _coerce_chunk, _coerce_doc
    docs = [_coerce_doc(d) for d in documents]
    chunk_list = [_coerce_chunk(c) for c in chunks]
    by_id = {c.id: c for c in chunk_list}
    vocab = stage_vocabulary(docs, extractor)
    out: dict = {}
    for doc in docs:
        owned = [by_id[i] for i in doc.chunk_ids if i in by_id] if doc.chunk_ids else list(chunk_list)
        mentions = stage_mentions(vocab, owned).mentions if vocab.entities else {}
        evocab: dict = {}
        try:
            raw = list(extractor(doc))
        except Exception:
            raw = []
        _merge_vocabulary(evocab, raw if isinstance(raw, list) else list(raw))
        out[doc.id] = {
            "entities": list(evocab.values()), "mentions": dict(mentions),
            "chunk_embeddings": {c.id: list(c.embedding) for c in owned if c.embedding},
            "chunk_texts": {c.id: c.text for c in owned},
            "chunk_ids": [c.id for c in owned],
        }
    return out

def _reconcile(per_doc: dict, alias_map: Mapping | None = None):
    """Merge entities ONLY on explicit rules; return (entities, key_map).

    Rules: (1) identical normalized name; (2) a declared alias mapping:
    the caller-supplied ``alias_map`` {alias name -> canonical name}, or
    an alias declared in a vocabulary record whose normalized form is
    itself the name of another extracted entity. Name SIMILARITY alone
    never merges: 'Odin' and 'Odinson' stay distinct unless a rule says
    otherwise.
    """
    vocab: dict = {}
    for contrib in per_doc.values():
        _merge_vocabulary(vocab, list(contrib["entities"]))
    amap: dict[str, str] = {}
    for alias, canon in (alias_map or {}).items():
        amap[_normalize_name(str(alias))] = _normalize_name(str(canon))
    for key, ent in vocab.items():
        for a in ent.get("aliases") or []:
            ak = _normalize_name(a)
            if ak in vocab and ak != key:
                amap.setdefault(ak, key)
    def root(k: str) -> str:
        seen = set()
        while k in amap and amap[k] != k and k not in seen:
            seen.add(k); k = amap[k]
        return k
    key_map = {k: root(k) for k in vocab}
    merged: dict[str, dict] = {}
    for key in sorted(vocab):
        r = key_map[key]; ent = vocab[key]
        if r not in merged:
            base = vocab.get(r, ent)
            merged[r] = {"name": base["name"], "kind": base["kind"], "aliases": list(base.get("aliases") or [])}
        if key != r:
            merged[r]["aliases"] = sorted({*merged[r]["aliases"], ent["name"], *(ent.get("aliases") or [])})
        else:
            merged[r]["aliases"] = sorted({*merged[r]["aliases"], *(ent.get("aliases") or [])})
    entities = []
    for r in sorted(merged):
        clean = _sanitize_entity(merged[r])
        if clean is not None:
            entities.append(clean)
    # key_map must point at keys that survive sanitization
    surviving = {_normalize_name(e["name"]) for e in entities}
    key_map = {k: (v if v in surviving else k) for k, v in key_map.items()}
    return entities, key_map

def _global_mentions(per_doc: dict, key_map: Mapping) -> dict[str, list[int]]:
    acc: dict[str, set] = {}
    for contrib in per_doc.values():
        for k, ids in contrib["mentions"].items():
            acc.setdefault(key_map.get(k, k), set()).update(ids)
    return {k: sorted(v) for k, v in acc.items() if v}

def _global_chunks(per_doc: dict) -> list[Chunk]:
    texts: dict[int, str] = {}; embs: dict[int, list] = {}
    for contrib in per_doc.values():
        texts.update(contrib["chunk_texts"]); embs.update(contrib["chunk_embeddings"])
    return [Chunk(cid, texts.get(cid, ""), tuple(embs.get(cid, ()))) for cid in sorted(set(texts) | set(embs))]

# ---------------------------------------------------------------------------
# Incremental snapshot (roadmap \u00a75.3 steps 7-12)
# ---------------------------------------------------------------------------

def incremental_snapshot(old_snapshot: GraphSnapshot, old_per_doc: Mapping | None,
                         new_per_doc: Mapping | None, *, chunks=None, embedder=None,
                         predicates=None, top_k: int = 6, min_sim: float = 0.55,
                         window: int = 120, alias_map: Mapping | None = None,
                         old_embeddings: Mapping | None = None):
    """Build the new snapshot from per-document contributions, bounded to
    the affected set. Returns (new_snapshot, delta, report).

    Semantics: changed/removed documents retract their contributions
    (reference counting over the remaining documents); entity embeddings
    are recomputed ONLY for affected entities (entities in changed docs
    or whose mention sets changed) and reused verbatim otherwise; edges
    are re-derived for affected entities and their old/new top-K
    neighbourhood (both displacement directions), edges between two
    untouched entities are carried over; a predicate is reevaluated ONLY
    when its edge's co-occurrence evidence changed, otherwise the old
    predicate is carried over with the new similarity.
    """
    old_pd = {k: _norm_contrib(v) for k, v in (old_per_doc or {}).items()}
    new_pd = {k: _norm_contrib(v) for k, v in (new_per_doc or {}).items()}
    changed_docs = sorted([d for d in set(old_pd) | set(new_pd)
                           if _canonical(old_pd.get(d)) != _canonical(new_pd.get(d))], key=str)
    old_entities, old_kmap = _reconcile(old_pd, alias_map)
    new_entities, new_kmap = _reconcile(new_pd, alias_map)
    old_mentions = _global_mentions(old_pd, old_kmap)
    new_mentions = _global_mentions(new_pd, new_kmap)
    # --- affected entities ---
    affected: set[str] = set()
    for d in changed_docs:
        for src, kmap in ((old_pd.get(d), old_kmap), (new_pd.get(d), new_kmap)):
            if src:
                for e in src["entities"]:
                    affected.add(kmap.get(_normalize_name(e["name"]), _normalize_name(e["name"])))
                for k in src["mentions"]:
                    affected.add(kmap.get(k, k))
    for k in set(old_mentions) | set(new_mentions):
        if old_mentions.get(k) != new_mentions.get(k):
            affected.add(k)
    affected |= (set(new_mentions) - set(old_mentions)) | (set(old_mentions) - set(new_mentions))
    # --- chunks ---
    if chunks is not None:
        from skein.stages import _coerce_chunk
        chunk_list = [_coerce_chunk(c) for c in chunks]
    else:
        chunk_list = _global_chunks(new_pd)
    # --- embeddings: reuse unaffected, recompute affected only ---
    if old_embeddings is not None:
        old_emb: dict[str, list[float]] = {_normalize_name(str(k)): [float(x) for x in v] for k, v in old_embeddings.items()}
    elif old_mentions:
        old_chunk_list = _global_chunks(old_pd)
        old_emb = stage_embeddings(MentionsOutput(mentions=old_mentions), old_chunk_list).embeddings
    else:
        old_emb = {}
    recomputed_keys = sorted(k for k in new_mentions if k in affected or k not in old_emb)
    reused_keys = sorted(k for k in new_mentions if k not in recomputed_keys)
    new_emb: dict[str, list[float]] = {k: list(old_emb[k]) for k in reused_keys}
    if recomputed_keys:
        sub = MentionsOutput(mentions={k: new_mentions[k] for k in recomputed_keys})
        new_emb.update(stage_embeddings(sub, chunk_list).embeddings)
    keys = sorted(new_emb)
    name_of = {_normalize_name(e["name"]): e["name"] for e in new_entities}
    # --- edges: re-derive rows for the affected neighbourhood ---
    old_keys = sorted(old_emb)
    old_edge_by_keys: dict[tuple[str, str], float] = {}
    if len(old_keys) >= 2:
        old_eo = stage_edges(EmbeddingsOutput(embeddings=old_emb), top_k=top_k, min_sim=min_sim)
        for a, b, s in old_eo.edges:
            old_edge_by_keys[(old_keys[a], old_keys[b])] = float(s)
    old_adj: dict[str, set] = {}
    for (a, b) in old_edge_by_keys:
        old_adj.setdefault(a, set()).add(b); old_adj.setdefault(b, set()).add(a)
    idx = {k: i for i, k in enumerate(keys)}
    mat = np.stack([np.asarray(new_emb[k], dtype=np.float32) for k in keys]) if keys else np.zeros((0, 1), dtype=np.float32)
    sim_mat = (mat @ mat.T) if keys else mat
    R: set[str] = {k for k in affected if k in idx}
    # closure: old neighbours (transitively, so no carried edge crosses R)
    # plus entities a changed entity would newly enter the top-K of.
    for _ in range(len(keys) + 2):
        grew = False
        for k in list(R):
            for nb in old_adj.get(k, ()):
                if nb in idx and nb not in R:
                    R.add(nb); grew = True
        for k in keys:
            if k in R:
                continue
            ki = idx[k]
            for a in list(R):
                s = float(sim_mat[idx[a], ki])
                if s < min_sim:
                    continue
                rank = sum(1 for j in range(len(keys)) if j != ki and float(sim_mat[ki, j]) > s)
                if rank < top_k:
                    R.add(k); grew = True; break
        if not grew:
            break
    k_top = min(top_k, len(keys) - 1) if len(keys) >= 2 else 0
    row_pairs: dict[str, dict[str, float]] = {}
    for k in R:
        i = idx[k]; row = np.array(sim_mat[i], dtype=np.float64); row[i] = -1.0
        order = sorted(range(len(keys)), key=lambda j: (-float(row[j]), j))[:k_top] if k_top else []
        sel: dict[str, float] = {}
        for j in order:
            s = float(sim_mat[i, j])
            if j != i and s >= min_sim:
                sel[keys[j]] = s
        row_pairs[k] = sel
    edge_map: dict[tuple[str, str], float] = {}
    for (a, b), s in old_edge_by_keys.items():
        if a in idx and b in idx and a not in R and b not in R:
            edge_map[(a, b) if a < b else (b, a)] = s
    for k, sel in row_pairs.items():
        for other, s in sel.items():
            pair = (k, other) if k < other else (other, k)
            edge_map[pair] = max(s, edge_map.get(pair, -1.0))
    edge_list = sorted((idx[a], idx[b], float(s)) for (a, b), s in edge_map.items())
    edges_out = EdgesOutput(edges=edge_list).validate(len(keys)) if True else None
    # --- predicates: reevaluate only on changed evidence ---
    mentions_sets = {k: set(v) for k, v in new_mentions.items()}
    edge_chunks = _cooccurrence_chunks_per_edge(edge_list, keys, mentions_sets) if edge_list else {}
    old_rel_by_pair = {(r["subject"], r["object"]): r for r in old_snapshot.relations}
    carried: dict = {}; reeval: list = []
    for (a, b), ev in sorted(edge_chunks.items()):
        pair_names = (name_of.get(keys[a], keys[a]), name_of.get(keys[b], keys[b]))
        old_rel = old_rel_by_pair.get(pair_names) or old_rel_by_pair.get((pair_names[1], pair_names[0]))
        if old_rel is not None and list(old_rel["evidence"]) == list(ev) and {old_rel["subject"], old_rel["object"]} == set(pair_names):
            carried[(a, b)] = (old_rel["predicate"], list(ev))
        else:
            reeval.append((a, b))
    reevaled: dict = {}
    if reeval:
        if embedder is None:
            raise ValueError("embedder required: some predicates need reevaluation")
        sim_lookup = {(a, b): s for a, b, s in edge_list}
        sub_edges = EdgesOutput(edges=sorted((a, b, sim_lookup[(a, b)]) for a, b in reeval))
        names = [name_of.get(k, k) for k in keys]
        reevaled = stage_predicates(sub_edges, keys, names, MentionsOutput(mentions=new_mentions),
                                     chunk_list, embedder, predicates=predicates, window=window).predicates
    preds_all = dict(reevaled); preds_all.update(carried)
    # --- assemble ---
    vocab_out = VocabularyOutput(entities=new_entities, total_documents=len(new_pd), failed_documents=0)
    snap = assemble_graph(vocab_out, MentionsOutput(mentions=new_mentions),
                          EmbeddingsOutput(embeddings=new_emb), edges_out,
                          PredicatesOutput(predicates=preds_all))
    delta = diff_generations(old_snapshot, snap)
    report = {
        "changed_docs": changed_docs,
        "affected_entities": sorted(name_of.get(k, k) for k in affected if k in new_mentions or k in old_mentions),
        "entities_recomputed": sorted(name_of.get(k, k) for k in recomputed_keys if k in new_emb),
        "entities_reused": sorted(name_of.get(k, k) for k in reused_keys if k in new_emb),
        "edges_reevaluated": sorted([name_of.get(a, a), name_of.get(b, b)] for (a, b) in edge_map if a in R or b in R),
        "n_edges_reevaluated": sum(1 for (a, b) in edge_map if a in R or b in R),
        "predicates_reevaluated": sorted([name_of.get(keys[a], keys[a]), name_of.get(keys[b], keys[b])] for a, b in reeval),
        "n_predicates_reevaluated": len(reeval),
        "predicates_carried": sorted([name_of.get(keys[a], keys[a]), name_of.get(keys[b], keys[b])] for a, b in carried),
        "n_predicates_carried": len(carried),
    }
    return snap, delta, report

def snapshot_from_contributions(per_doc: Mapping, **kw):
    """Full snapshot from contributions alone (incremental from empty)."""
    snap, _delta, _report = incremental_snapshot(GraphSnapshot(), {}, per_doc, **kw)
    return snap
