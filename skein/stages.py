
"""Pure stage output contracts + in-memory pipeline for the old Skein algorithm (S-004).

Roadmap: docs/roadmaps/... \u00a75.1 preserve old algorithm as full_rebuild_v1,
\u00a75.2 per-stage persisted fields, \u00a719 S-004 pure stage contracts.
No DB, no network: callers supply chunks/documents as plain data, an
extractor callable (stands in for the 1 LLM call/doc) and an embedder
callable (stands in for Ollama embeddings).
"""
from __future__ import annotations
import hashlib, json, math
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping, Sequence
import numpy as np
from skein.core import (DEFAULT_PREDICATES, _closest_mention_pair_span,
    _cooccurrence_chunks_per_edge, _collect_predicate_spans, _entity_regex,
    _merge_vocabulary, _normalize_name, _sanitize_entity, _unit_rows, build_edges)

Extractor = Callable[[object], Iterable[object]]
Embedder = Callable[[list[str]], object]

def _is_int(x): return isinstance(x, int) and not isinstance(x, bool)

@dataclass
class Chunk:
    id: int; text: str; embedding: tuple[float, ...] = ()
@dataclass
class Document:
    id: int; title: str = ""; text: str = ""; chunk_ids: tuple[int, ...] = ()

def _coerce_chunk(c):
    if isinstance(c, Chunk): return c
    if isinstance(c, Mapping): return Chunk(int(c["id"]), str(c["text"]), tuple(float(v) for v in c.get("embedding", ()) or ()))
    if isinstance(c, (tuple, list)):
        emb = tuple(float(v) for v in c[2]) if len(c) > 2 and c[2] is not None else ()
        return Chunk(int(c[0]), str(c[1]), emb)
    return Chunk(int(c.id), str(c.text), tuple(float(v) for v in getattr(c, "embedding", ()) or ()))
def _coerce_doc(d):
    if isinstance(d, Document): return d
    if isinstance(d, Mapping): return Document(int(d.get("id", 0)), str(d.get("title", "")), str(d.get("text", "")), tuple(int(x) for x in d.get("chunk_ids", ()) or ()))
    return Document(int(getattr(d, "id", 0)), str(getattr(d, "title", "")), str(getattr(d, "text", "")), tuple(int(x) for x in getattr(d, "chunk_ids", ()) or ()))

# ---------- Contracts ----------
@dataclass
class VocabularyOutput:
    entities: list[dict] = field(default_factory=list)
    total_documents: int = 0; failed_documents: int = 0
    def validate(self): return validate_vocabulary_output(self)
@dataclass
class MentionsOutput:
    mentions: dict[str, list[int]] = field(default_factory=dict)
    def validate(self, vocab=None): return validate_mentions_output(self, vocab)
@dataclass
class EmbeddingsOutput:
    embeddings: dict[str, list[float]] = field(default_factory=dict)
    def validate(self): return validate_embeddings_output(self)
@dataclass
class EdgesOutput:
    edges: list[tuple[int, int, float]] = field(default_factory=list)
    def validate(self, n=None): return validate_edges_output(self, n)
@dataclass
class PredicatesOutput:
    predicates: dict[tuple[int, int], tuple[str, list[int]]] = field(default_factory=dict)
    def validate(self, vocab=None): return validate_predicates_output(self, vocab)
@dataclass
class GraphSnapshot:
    entities: list[dict] = field(default_factory=list)
    entity_chunks: dict[str, list[int]] = field(default_factory=dict)
    relations: list[dict] = field(default_factory=list)
    def validate(self): return validate_graph_snapshot(self)
    def to_dict(self):
        return {"entities": [{"kind": e["kind"], "mentions": int(e["mentions"]), "name": e["name"]} for e in self.entities],
                "entity_chunks": {k: list(v) for k, v in sorted(self.entity_chunks.items())},
                "relations": [{"evidence": list(r["evidence"]), "object": r["object"], "predicate": r["predicate"], "sim": float(r["sim"]), "subject": r["subject"]} for r in self.relations]}
    def canonical_json(self): return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    def content_hash(self): return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()
    @property
    def hash(self): return self.content_hash()

def validate_vocabulary_output(o):
    if not isinstance(o, VocabularyOutput): raise ValueError("VocabularyOutput required")
    if not _is_int(o.total_documents) or not _is_int(o.failed_documents) or o.total_documents < 0 or o.failed_documents < 0 or o.failed_documents > o.total_documents: raise ValueError("invalid document counts")
    if not isinstance(o.entities, list): raise ValueError("entities must be a list")
    seen=set()
    for e in o.entities:
        s=_sanitize_entity(e)
        if s is None or s != e: raise ValueError(f"entity not sanitized: {e!r}")
        k=_normalize_name(e["name"])
        if k in seen: raise ValueError(f"duplicate entity key: {k}")
        seen.add(k)
    return o
def validate_mentions_output(o, vocab=None):
    if not isinstance(o, MentionsOutput) or not isinstance(o.mentions, dict): raise ValueError("MentionsOutput required")
    keys=None
    if vocab is not None: keys={_normalize_name(e["name"]) for e in (vocab.entities if isinstance(vocab, VocabularyOutput) else vocab)}
    for k, v in o.mentions.items():
        if not isinstance(k, str) or not k: raise ValueError("mention key must be non-empty str")
        if keys is not None and k not in keys: raise ValueError(f"dangling mention key: {k}")
        if not isinstance(v, list) or any(not _is_int(x) for x in v) or v != sorted(v) or len(v) != len(set(v)): raise ValueError(f"mention chunk ids for {k} must be sorted unique ints")
    return o
def validate_embeddings_output(o, tol=1e-3):
    if not isinstance(o, EmbeddingsOutput) or not isinstance(o.embeddings, dict): raise ValueError("EmbeddingsOutput required")
    dim=None
    for k, v in o.embeddings.items():
        if not isinstance(k, str) or not k: raise ValueError("embedding key must be non-empty str")
        if not isinstance(v, (list, tuple)) or not v: raise ValueError(f"embedding for {k} must be non-empty sequence")
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(float(x)) for x in v): raise ValueError(f"embedding for {k} must be finite numbers")
        if dim is None: dim=len(v)
        elif len(v) != dim: raise ValueError("inconsistent embedding dimension")
        n=math.sqrt(sum(float(x)*float(x) for x in v))
        if n == 0: raise ValueError(f"embedding for {k} is zero")
        if abs(n-1.0) > tol: raise ValueError(f"embedding for {k} is not unit-normalized")
    return o
def validate_edges_output(o, n_entities=None):
    if not isinstance(o, EdgesOutput) or not isinstance(o.edges, list): raise ValueError("EdgesOutput required")
    seen=set()
    for e in o.edges:
        if not isinstance(e, (list, tuple)) or len(e) != 3: raise ValueError(f"malformed edge: {e!r}")
        a,b,s=e
        if not _is_int(a) or not _is_int(b): raise ValueError("edge indices must be ints")
        if not a < b: raise ValueError(f"edge must have a<b: {e!r}")
        if a < 0 or (n_entities is not None and b >= n_entities): raise ValueError(f"edge index out of range: {e!r}")
        if isinstance(s, bool) or not isinstance(s, (int,float)) or not math.isfinite(float(s)) or not -1.0 <= float(s) <= 1.0: raise ValueError(f"edge sim out of range: {e!r}")
        if (a,b) in seen: raise ValueError(f"duplicate edge: {e!r}")
        seen.add((a,b))
    return o
def validate_predicates_output(o, predicate_vocab=None):
    if not isinstance(o, PredicatesOutput) or not isinstance(o.predicates, dict): raise ValueError("PredicatesOutput required")
    allowed=set(predicate_vocab) if predicate_vocab is not None else None
    for key, val in o.predicates.items():
        if not isinstance(key, tuple) or len(key)!=2 or not all(_is_int(x) for x in key) or not key[0] < key[1]: raise ValueError(f"malformed predicate key: {key!r}")
        if not isinstance(val, (list,tuple)) or len(val)!=2: raise ValueError(f"malformed predicate value: {val!r}")
        pred, ev = val
        if not isinstance(pred, str) or not pred: raise ValueError("predicate must be non-empty str")
        if allowed is not None and pred not in allowed: raise ValueError(f"unknown predicate: {pred}")
        if not isinstance(ev, list) or not ev or any(not _is_int(x) for x in ev): raise ValueError("evidence must be non-empty list of ints")
    return o
def validate_graph_snapshot(o):
    if not isinstance(o, GraphSnapshot): raise ValueError("GraphSnapshot required")
    names=set()
    for e in o.entities:
        if not isinstance(e, dict) or set(e.keys()) != {"name","kind","mentions"}: raise ValueError(f"malformed snapshot entity: {e!r}")
        if not isinstance(e["name"], str) or not e["name"] or not isinstance(e["kind"], str) or not _is_int(e["mentions"]) or e["mentions"] < 0: raise ValueError(f"malformed snapshot entity: {e!r}")
        if e["name"] in names: raise ValueError("duplicate snapshot entity")
        names.add(e["name"])
    for k,v in o.entity_chunks.items():
        if k not in names: raise ValueError(f"snapshot entity_chunks dangling key: {k}")
        if v != sorted(v): raise ValueError("snapshot entity_chunks must be sorted")
    for r in o.relations:
        if not isinstance(r, dict) or set(r.keys()) != {"subject","predicate","object","sim","evidence"}: raise ValueError(f"malformed relation: {r!r}")
        if r["subject"] not in names or r["object"] not in names or r["subject"]==r["object"]: raise ValueError(f"relation endpoints must be known distinct entities: {r!r}")
        if not isinstance(r["predicate"], str) or not r["predicate"]: raise ValueError("relation predicate required")
        if not math.isfinite(float(r["sim"])) or not -1.0 <= float(r["sim"]) <= 1.0: raise ValueError("relation sim out of range")
        if not r["evidence"]: raise ValueError("relation evidence must be non-empty")
    return o

# ---------- Pure stages ----------
def stage_vocabulary(documents, extractor):
    docs=[_coerce_doc(d) for d in documents]; vocab={}; failed=0
    for doc in docs:
        try: raw=list(extractor(doc))
        except Exception: failed+=1; continue
        _merge_vocabulary(vocab, raw if isinstance(raw, list) else list(raw))
    out=VocabularyOutput(entities=list(vocab.values()), total_documents=len(docs), failed_documents=failed)
    return out.validate()
def discover_vocabulary_pure(documents, extractor): return stage_vocabulary(documents, extractor)

def stage_mentions(vocab, chunks):
    cs=[_coerce_chunk(c) for c in chunks]
    patterns={_normalize_name(e["name"]): [_entity_regex(n) for n in [e["name"], *e["aliases"]]] for e in vocab.entities}
    mentions={k: set() for k in patterns}
    for c in cs:
        for k, pats in patterns.items():
            if any(p.search(c.text) for p in pats): mentions[k].add(c.id)
    out=MentionsOutput(mentions={k: sorted(v) for k,v in mentions.items() if v})
    return out.validate(vocab)
def find_mentions_pure(vocab, chunks): return stage_mentions(vocab, chunks)

def stage_embeddings(mentions, chunks):
    cs={c.id: c for c in (_coerce_chunk(x) for x in chunks)}
    chunk_embs={}
    for cid, c in cs.items():
        if not c.embedding: continue
        v=np.array(c.embedding, dtype=np.float32)
        if v.ndim!=1 or not v.size or not np.isfinite(v).all() or not np.any(v): continue
        n=np.linalg.norm(v.astype(np.float64))
        if n>0: chunk_embs[cid]=v/n
    out={}
    m = mentions.mentions if isinstance(mentions, MentionsOutput) else mentions
    for key, chunk_ids in m.items():
        vs=[chunk_embs[c] for c in chunk_ids if c in chunk_embs]
        if not vs: continue
        mean=np.mean(vs, axis=0); n=np.linalg.norm(mean.astype(np.float64))
        if np.isfinite(n) and n>0: out[key]=(mean/n).astype(np.float32).tolist()
    res=EmbeddingsOutput(embeddings=out); return res.validate()
def compute_entity_embeddings_pure(mentions, chunks): return stage_embeddings(mentions, chunks)

def sorted_keys(embeddings): return sorted(embeddings.embeddings.keys())
def stage_edges(embeddings, *, top_k=6, min_sim=0.55):
    keys=sorted_keys(embeddings)
    if len(keys)<2: 
        out=EdgesOutput(edges=[]); return out.validate(len(keys))
    mat=np.stack([np.asarray(embeddings.embeddings[k], dtype=np.float32) for k in keys])
    raw=build_edges(keys, mat, top_k=top_k, min_sim=min_sim)
    # Cosine sims are computed in float32 here; a true 1.0 can land a
    # float32 epsilon above 1 (e.g. 1.0000002) and trip the EdgesOutput
    # invariant. Clamp to the cosine bound [-1, 1] — the mathematically
    # true range — so valid near-duplicate entities cannot kill a build.
    out=EdgesOutput(edges=sorted([(int(a),int(b),min(1.0,max(-1.0,float(s)))) for a,b,s in raw]))
    return out.validate(len(keys))
def build_edges_pure(embeddings, **kw): return stage_edges(embeddings, **kw)

def stage_predicates(edges, keys, names_canonical, mentions, chunks, embedder, predicates=None, window=120):
    preds=list(predicates or DEFAULT_PREDICATES)
    edge_list=edges.edges if isinstance(edges, EdgesOutput) else list(edges)
    if not edge_list: 
        out=PredicatesOutput(predicates={}); return out.validate(preds)
    pred_emb=_unit_rows(np.asarray(embedder([f"is {p.replace(chr(95), chr(32))}" for p in preds]), dtype=np.float64))
    m = mentions.mentions if isinstance(mentions, MentionsOutput) else mentions
    mentions_sets={k: set(v) for k,v in m.items()}
    edge_chunks=_cooccurrence_chunks_per_edge(edge_list, list(keys), mentions_sets)
    if not edge_chunks: 
        out=PredicatesOutput(predicates={}); return out.validate(preds)
    cs=[_coerce_chunk(c) for c in chunks]; chunk_text={c.id: c.text for c in cs}
    span_texts, span_groups=_collect_predicate_spans(edge_chunks, chunk_text, list(names_canonical), window)
    if not span_texts: 
        out=PredicatesOutput(predicates={}); return out.validate(preds)
    span_emb=_unit_rows(np.asarray(embedder(span_texts), dtype=np.float64))
    result={}
    for (a,b), idxs in span_groups.items():
        v=np.mean(span_emb[idxs], axis=0); n=np.linalg.norm(v)
        if n>0: v=v/n
        scores=pred_emb @ v; best=int(np.argmax(scores))
        result[(a,b)]=(preds[best], list(edge_chunks[(a,b)]))
    out=PredicatesOutput(predicates=result); return out.validate(preds)
def snap_predicates_pure(edges, keys, names_canonical, mentions, chunks, embedder, **kw): return stage_predicates(edges, keys, names_canonical, mentions, chunks, embedder, **kw)

def assemble_graph(vocab, mentions, embeddings, edges, predicates):
    keys=sorted_keys(embeddings) if isinstance(embeddings, EmbeddingsOutput) else sorted(embeddings.keys())
    by_key={_normalize_name(e["name"]): e for e in vocab.entities}
    entities=[]; entity_chunks={}
    m = mentions.mentions if isinstance(mentions, MentionsOutput) else mentions
    for k in keys:
        if k not in by_key: raise ValueError(f"embedding key not in vocabulary: {k}")
        e=by_key[k]; entities.append({"name": e["name"], "kind": e["kind"], "mentions": len(m.get(k, []))})
        entity_chunks[e["name"]]=sorted(m.get(k, []))
    entities.sort(key=lambda e: _normalize_name(e["name"]))
    entity_chunks={e["name"]: entity_chunks[e["name"]] for e in entities}
    sim_map={(a,b): float(s) for a,b,s in (edges.edges if isinstance(edges, EdgesOutput) else edges)}
    p = predicates.predicates if isinstance(predicates, PredicatesOutput) else predicates
    relations=[]
    for (a,b), (pred, ev) in p.items():
        if (a,b) not in sim_map: raise ValueError(f"predicate edge missing from edges: {(a,b)}")
        relations.append({"subject": [by_key[k]["name"] for k in keys][a], "predicate": pred, "object": [by_key[k]["name"] for k in keys][b], "sim": sim_map[(a,b)], "evidence": list(ev)})
    relations.sort(key=lambda r: (_normalize_name(r["subject"]), _normalize_name(r["object"]), r["predicate"]))
    snap=GraphSnapshot(entities=entities, entity_chunks=entity_chunks, relations=relations)
    return snap.validate()

def run_pure_pipeline(documents, chunks, extractor, embedder, *, predicates=None, top_k=6, min_sim=0.55, window=120):
    chunks=list(chunks)
    vocab=stage_vocabulary(documents, extractor)
    if not vocab.entities: return GraphSnapshot().validate()
    mentions=stage_mentions(vocab, chunks)
    if not mentions.mentions: return GraphSnapshot().validate()
    embeddings=stage_embeddings(mentions, chunks)
    if not embeddings.embeddings: return GraphSnapshot().validate()
    edges=stage_edges(embeddings, top_k=top_k, min_sim=min_sim)
    keys=sorted_keys(embeddings); by_key={_normalize_name(e["name"]): e for e in vocab.entities}
    names=[by_key[k]["name"] for k in keys]
    preds=stage_predicates(edges, keys, names, mentions, chunks, embedder, predicates=predicates, window=window)
    return assemble_graph(vocab, mentions, embeddings, edges, preds)
# Backwards-friendly alias: old algorithm preserved as full_rebuild_v1
full_rebuild_v1 = run_pure_pipeline
