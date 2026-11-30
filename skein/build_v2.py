"""Skein v2 build runner: wiring-over composition of the pure stages.

Slice 1 of the Skein v2 wiring-over campaign. This module composes the
already-proven pieces without changing their behaviour:

* ``skein.stages``   — the pure v2 stage contracts (S-004),
* ``skein.cache``    — the persistent per-document extraction cache (S-005),
* ``skein.generations`` — staged generations + atomic publish (S-007),
* ``skein.build_guard`` — build lock + failed-document coverage gate,
* ``skein.core``     — the v1 pipeline, reused verbatim for the LLM call,
  response parsing, vocabulary merging, name normalization and the
  corpus fingerprint.

Flow (mirrors v1 ``build_skein`` ordering): policy validation, build
lock, schema, fingerprint, cached per-document vocabulary discovery,
coverage gate, pure-stage composition, corpus-unchanged check, staged
generation + validation, materialize into the live tables in ONE
transaction, then publish the generation pointer. Any failure before
materialize leaves the previous graph untouched.

Slice 2 adds the incremental path: per-document contributions are kept
SLIM (entities + mentions + chunk ids only — never chunk texts or chunk
embeddings) in ``skein.contributions``; in ``auto`` mode a build first
tries ``generations.incremental_snapshot`` over the previous published
generation's contributions, rehydrated from the corpus DB, and falls
back to the full composition above on any failed precondition or error.

Why mentioned-only chunk embeddings are faithful rehydration: an
entity's embedding (``stages.stage_embeddings``) is a mean over exactly
the chunks that mention it, so an entity embedding needs vectors for
mentioned chunks only; ``incremental_snapshot`` derives the OLD entity
embeddings (``old_embeddings=None``) from the old records' stored chunk
embeddings over the old global mention sets — again mentioned chunks
only; and predicate span texts come from co-occurrence chunks, which
are by construction chunks mentioning BOTH endpoints, whose texts the
runner supplies through the enriched ``chunks`` argument (all corpus
chunk texts), not through the records. Verified against
``incremental_snapshot``'s body: with ``chunks`` supplied, the records'
``chunk_embeddings`` are consumed ONLY for the old-embedding derivation
and for changed-document detection, both of which the mentioned-only
rehydration serves exactly.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Sequence

import httpx
import numpy as np
from pgvector.psycopg import register_vector

from skein import build_guard, core, stages
from skein.cache import (ExtractionCache, IdentityParams, SourceDocument,
                         build_manifest, extract_with_cache)
from skein.contributions import ContributionsStore
from skein.core import SYSTEM_VOCAB, _ollama_chat, _ollama_embed, _parse_vocab_response
from skein.generations import GenerationStore, incremental_snapshot
from skein.schema import schema_apply

__all__ = [
    "LoadedDoc", "LoadedCorpus", "load_corpus", "make_extractor",
    "make_embedder", "identity_for", "fetch_chunk_embeddings",
    "compose_snapshot", "materialize", "run_build_v2", "default_state_dir",
    "build_slim_contributions", "rehydrate", "compose_incremental",
    "load_incremental_base",
]


def default_state_dir() -> Path:
    return Path(os.environ.get("SKEIN_V2_STATE_DIR", Path.home() / ".local" / "state" / "skein-v2"))


# ---------------------------------------------------------------------------
# Corpus loading
# ---------------------------------------------------------------------------

@dataclass
class LoadedDoc:
    id: int
    title: str
    document: stages.Document
    source_document: SourceDocument
    samples: list[str] = field(default_factory=list)
    chunk_ids: tuple[int, ...] = ()


@dataclass
class LoadedCorpus:
    documents: list[LoadedDoc] = field(default_factory=list)
    chunks_all: list[stages.Chunk] = field(default_factory=list)
    titles: dict = field(default_factory=dict)
    samples: dict = field(default_factory=dict)

    def __post_init__(self):
        if not self.titles:
            self.titles = {d.id: d.title for d in self.documents}
        if not self.samples:
            self.samples = {d.id: list(d.samples) for d in self.documents}

    @property
    def source_documents(self) -> list[SourceDocument]:
        return [d.source_document for d in self.documents]

    @property
    def stage_documents(self) -> list[stages.Document]:
        return [d.document for d in self.documents]


def load_corpus(db_url: str) -> LoadedCorpus:
    """Load documents, chunks and per-doc v1 samples from the corpus DB.

    Chunk grouping uses ONE query ordered by (document_id, chunk_index,
    id); the per-doc samples use the exact v1 query from
    ``core.discover_vocabulary`` (mod-7 stride, LIMIT 6, 1800 chars) so
    the extractor prompts are byte-identical to v1 — parity beats the
    extra per-doc queries.
    """
    with core._connect(db_url) as conn, conn.cursor() as cur:
        cur.execute("SELECT id, title FROM documents ORDER BY id")
        doc_rows = cur.fetchall()
        cur.execute(
            "SELECT id, document_id, text, chunk_index FROM chunks "
            "ORDER BY document_id, chunk_index, id")
        chunk_rows = cur.fetchall()
        samples_by_doc: dict[int, list[str]] = {}
        for doc_id, _title in doc_rows:
            cur.execute(
                "SELECT text FROM chunks WHERE document_id = %s "
                "ORDER BY (chunk_index %% 7), chunk_index LIMIT %s",
                (doc_id, 6),
            )
            samples_by_doc[doc_id] = [r[0][:1800] for r in cur.fetchall()]
    chunks_by_doc: dict[int, list[tuple[int, str]]] = {}
    all_chunks: list[tuple[int, str]] = []
    for cid, doc_id, text, _idx in chunk_rows:
        chunks_by_doc.setdefault(doc_id, []).append((cid, text))
        all_chunks.append((cid, text))
    all_chunks.sort(key=lambda p: p[0])
    documents: list[LoadedDoc] = []
    for doc_id, title in doc_rows:
        pairs = chunks_by_doc.get(doc_id, [])
        chunk_ids = tuple(cid for cid, _ in pairs)
        documents.append(LoadedDoc(
            id=doc_id, title=title,
            document=stages.Document(doc_id, title, "", chunk_ids),
            source_document=SourceDocument(doc_id, title, "", tuple(pairs), None, ""),
            samples=samples_by_doc.get(doc_id, []),
            chunk_ids=chunk_ids,
        ))
    return LoadedCorpus(
        documents=documents,
        chunks_all=[stages.Chunk(cid, text, ()) for cid, text in all_chunks],
    )


# ---------------------------------------------------------------------------
# Production extractor / embedder closures
# ---------------------------------------------------------------------------

def _resolve_doc_id(raw) -> object:
    if isinstance(raw, Mapping):
        if "doc_id" in raw:
            return raw["doc_id"]
        return raw.get("id")
    doc_id = getattr(raw, "doc_id", None)
    if doc_id is None:
        doc_id = getattr(raw, "id", None)
    return doc_id


def make_extractor(*, ollama_url: str, chat_model: str,
                   samples_by_doc: Mapping, titles: Mapping,
                   log: Callable[[str], None] | None = None):
    """Extractor closure for ``extract_with_cache``: one LLM call per doc.

    The user prompt is built EXACTLY as v1 ``discover_vocabulary`` builds
    it, and the reply is parsed with ``strict=True``. The extractor
    receives the RAW document object (a cache.SourceDocument from the
    runner); the doc id is resolved from ``doc_id``/``id``.
    """
    client: httpx.Client | None = None

    def extractor(raw):
        nonlocal client
        doc_id = _resolve_doc_id(raw)
        samples = samples_by_doc.get(doc_id) if doc_id is not None else None
        if not samples:
            raise ValueError(f"no samples for document {doc_id!r}")
        title = titles.get(doc_id, "")
        user = (f"Document title: {title}\n\nExcerpts:\n\n" +
                "\n\n---\n\n".join(samples) + "\n\nJSON:")
        if client is None:
            client = httpx.Client()
        raw_reply = _ollama_chat(client, ollama_url, chat_model, SYSTEM_VOCAB, user)
        return _parse_vocab_response(raw_reply, strict=True)

    return extractor


def make_embedder(*, ollama_url: str, embed_model: str):
    """Embedder closure matching the stages.Embedder callable shape."""
    client: httpx.Client | None = None

    def embedder(texts):
        nonlocal client
        if client is None:
            client = httpx.Client()
        return _ollama_embed(client, ollama_url, embed_model, list(texts))

    return embedder


def identity_for(*, chat_model: str, embed_model: str,
                 predicates: Sequence[str]) -> IdentityParams:
    """Cache identity for one v2 build: prompt + predicate vocab are
    content-hashed so any change invalidates cached extractions."""
    return IdentityParams(
        model_name=chat_model,
        model_version="",
        prompt_revision=hashlib.sha256(SYSTEM_VOCAB.encode()).hexdigest()[:12],
        schema_revision="sanitize-v1",
        sampling_strategy="6x1800-mod7",
        visibility_scope="",
        embedding_model_space=embed_model,
        predicate_vocab_version=hashlib.sha256("\n".join(predicates).encode()).hexdigest()[:12],
    )


# ---------------------------------------------------------------------------
# Chunk embeddings (same validity filtering as core.compute_entity_embeddings;
# normalization deferred to the stages, mirroring core)
# ---------------------------------------------------------------------------

def fetch_chunk_embeddings(db_url: str, chunk_ids) -> dict[int, tuple[float, ...]]:
    ids = sorted({int(c) for c in chunk_ids})
    if not ids:
        return {}
    out: dict[int, tuple[float, ...]] = {}
    with core._connect(db_url) as conn:
        register_vector(conn)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, embedding FROM chunks WHERE id = ANY(%s) AND embedding IS NOT NULL",
                (ids,))
            rows = cur.fetchall()
    for cid, emb in rows:
        v = np.array(emb, dtype=np.float32)
        if v.ndim != 1 or not v.size or not np.isfinite(v).all() or not np.any(v):
            continue
        # RAW vectors, deliberately not normalized here: the stages
        # normalize at use time exactly as core.compute_entity_embeddings
        # does (float64 division). Normalizing + casting to float32 at
        # fetch time truncated sub-ulp tails and left v2's entity means
        # ~1e-8 off v1's (measured in the parity diagnostics).
        out[int(cid)] = tuple(float(x) for x in v)
    return out


# ---------------------------------------------------------------------------
# Composition: cached extraction results -> GraphSnapshot via pure stages
# ---------------------------------------------------------------------------

def _merge_results(corpus: LoadedCorpus, results: Mapping) -> dict:
    merged: dict = {}
    for doc in corpus.documents:
        if doc.id in results:
            core._merge_vocabulary(merged, list(results[doc.id]))
    return merged


def compose_snapshot(corpus: LoadedCorpus, results: Mapping, embedder, *,
                     predicates=None, top_k: int = 6, min_sim: float = 0.55,
                     window: int = 120, db_url: str | None = None,
                     merged: dict | None = None,
                     chunk_embeddings: Mapping | None = None):
    """Compose a GraphSnapshot from per-doc extraction results.

    Mirrors ``stages.run_pure_pipeline`` step for step, except entity
    embeddings come from the corpus DB chunk vectors (fetched ONLY for
    mentioned chunks) instead of caller-supplied chunk embeddings.
    ``chunk_embeddings`` may be supplied by tests to stay DB-free.
    Returns (snapshot, embeddings_out).
    """
    if merged is None:
        merged = _merge_results(corpus, results)
    vocab_out = stages.VocabularyOutput(entities=list(merged.values()))
    vocab_out.validate()
    mentions_out = stages.stage_mentions(vocab_out, corpus.chunks_all)
    mentioned_ids = sorted({cid for ids in mentions_out.mentions.values() for cid in ids})
    if chunk_embeddings is None:
        if db_url is not None:
            chunk_embeddings = fetch_chunk_embeddings(db_url, mentioned_ids)
        else:
            chunk_embeddings = {c.id: c.embedding for c in corpus.chunks_all if c.embedding}
    enriched = [stages.Chunk(c.id, c.text, tuple(chunk_embeddings.get(c.id, ())))
                for c in corpus.chunks_all]
    embeddings_out = stages.stage_embeddings(mentions_out, enriched)
    if not embeddings_out.embeddings:
        raise RuntimeError("no usable entities discovered; previous Skein graph preserved")
    edges_out = stages.stage_edges(embeddings_out, top_k=top_k, min_sim=min_sim)
    keys = stages.sorted_keys(embeddings_out)
    by_key = {core._normalize_name(e["name"]): e for e in vocab_out.entities}
    names = [by_key[k]["name"] for k in keys]
    predicates_out = stages.stage_predicates(
        edges_out, keys, names, mentions_out, enriched, embedder,
        predicates=predicates, window=window)
    snapshot = stages.assemble_graph(vocab_out, mentions_out, embeddings_out, edges_out, predicates_out)
    return snapshot, embeddings_out


# ---------------------------------------------------------------------------
# Materialize: snapshot -> live tables, one transaction (mirrors core.persist)
# ---------------------------------------------------------------------------

def _materialize_with_cursor(cur, snapshot, embeddings, *, fingerprint: str, stats) -> int:
    emb_map = embeddings.embeddings if hasattr(embeddings, "embeddings") else dict(embeddings)
    cur.execute("DELETE FROM skein_relations")
    cur.execute("DELETE FROM skein_entity_chunks")
    cur.execute("DELETE FROM skein_entities")
    id_for_name: dict[str, int] = {}
    for ent in snapshot.entities:
        name = ent["name"]
        key = core._normalize_name(name)
        vector = np.asarray(emb_map[key], dtype=np.float32) if key in emb_map else None
        cur.execute(
            "INSERT INTO skein_entities (name, name_norm, kind, mentions, embedding) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (name, key, ent["kind"], int(ent["mentions"]), vector),
        )
        id_for_name[name] = cur.fetchone()[0]
    link_rows = [(id_for_name[name], cid)
                 for name, cids in snapshot.entity_chunks.items() if name in id_for_name
                 for cid in cids]
    if link_rows:
        cur.executemany(
            "INSERT INTO skein_entity_chunks (entity_id, chunk_id) VALUES (%s, %s)",
            link_rows)
    rel_rows = [(id_for_name[r["subject"]], r["predicate"], id_for_name[r["object"]],
                 float(r["sim"]), list(r["evidence"]))
                for r in snapshot.relations]
    if rel_rows:
        cur.executemany(
            "INSERT INTO skein_relations "
            "(subject_id, predicate, object_id, sim, evidence_chunk_ids) "
            "VALUES (%s, %s, %s, %s, %s)",
            rel_rows)
    stats_json = stats if isinstance(stats, str) else json.dumps(stats)
    cur.execute(
        "INSERT INTO skein_build (fingerprint, stats) VALUES (%s, %s) RETURNING id",
        (fingerprint, stats_json))
    return cur.fetchone()[0]


def materialize(db_url: str, snapshot, embeddings, *, fingerprint: str, stats) -> int:
    """Replace the live graph with `snapshot` in ONE transaction.

    Returns the skein_build row id. SQL execution lives in
    ``_materialize_with_cursor`` so tests can drive it with a fake cursor.
    """
    with core._connect(db_url) as conn:
        register_vector(conn)
        with conn.cursor() as cur:
            build_id = _materialize_with_cursor(
                cur, snapshot, embeddings, fingerprint=fingerprint, stats=stats)
        conn.commit()
    return build_id


# ---------------------------------------------------------------------------
# Slim contributions + incremental composition (Slice 2)
# ---------------------------------------------------------------------------

def build_slim_contributions(corpus: LoadedCorpus, results: Mapping,
                             vocab_out=None, global_mentions=None) -> dict:
    """Build the SLIM contribution records for a whole corpus.

    One shaping function for both saving and incremental comparison:
    entities are the doc's cached extraction results merged through
    ``core._merge_vocabulary`` (the same shaping
    ``generations.build_per_doc_contributions`` applies), and mentions
    are ``stages.stage_mentions`` of the GLOBAL vocabulary restricted to
    the chunks the doc owns. No LLM calls: `results` are Slice 1's cached
    extractions and mentions are regex over chunk texts. Records carry
    ONLY entities / mentions / chunk_ids — never texts or embeddings.
    """
    if vocab_out is None:
        merged = _merge_results(corpus, results)
        vocab_out = stages.VocabularyOutput(entities=list(merged.values()))
        vocab_out.validate()
    by_id = {c.id: c for c in corpus.chunks_all}
    out: dict = {}
    for doc in corpus.documents:
        owned = [by_id[cid] for cid in doc.chunk_ids if cid in by_id]
        if vocab_out.entities:
            mentions = dict(stages.stage_mentions(vocab_out, owned).mentions)
        else:
            mentions = {}
        if global_mentions is not None:
            mentions = {k: v for k, v in mentions.items() if k in global_mentions}
        evocab: dict = {}
        core._merge_vocabulary(evocab, list(results.get(doc.id, [])))
        out[doc.id] = {
            "entities": list(evocab.values()),
            "mentions": mentions,
            "chunk_ids": sorted(doc.chunk_ids),
        }
    return out


def rehydrate(per_doc_slim: Mapping, corpus: LoadedCorpus,
              chunk_embeddings_by_id: Mapping | None = None) -> dict:
    """Expand slim records into full contribution records.

    ``chunk_texts`` are the corpus texts of the doc's own chunks;
    ``chunk_embeddings`` covers the doc's MENTIONED chunk ids only (see
    the module docstring for why that is faithful). Vectors come from
    `chunk_embeddings_by_id` when supplied, else from any embeddings the
    corpus chunks themselves carry. The SAME function rehydrates old and
    new records, so ``incremental_snapshot``'s canonical-JSON changed-doc
    comparison compares like with like.
    """
    texts = {c.id: c.text for c in corpus.chunks_all}
    if chunk_embeddings_by_id is None:
        chunk_embeddings_by_id = {c.id: c.embedding for c in corpus.chunks_all if c.embedding}
    out: dict = {}
    for doc_id, rec in per_doc_slim.items():
        rec = rec or {}
        chunk_ids = [int(c) for c in (rec.get("chunk_ids") or [])]
        mentions = {str(k): sorted({int(x) for x in v})
                    for k, v in (rec.get("mentions") or {}).items()}
        mentioned = sorted({cid for ids in mentions.values() for cid in ids})
        out[int(doc_id)] = {
            "entities": [dict(e) for e in (rec.get("entities") or [])],
            "mentions": mentions,
            "chunk_embeddings": {cid: [float(x) for x in chunk_embeddings_by_id[cid]]
                                 for cid in mentioned if cid in chunk_embeddings_by_id},
            "chunk_texts": {cid: texts[cid] for cid in chunk_ids if cid in texts},
            "chunk_ids": chunk_ids,
        }
    return out


def load_incremental_base(store: GenerationStore,
                          contributions: ContributionsStore):
    """Precondition helper for the incremental path.

    Returns (old_snapshot, old_per_doc_slim) for the currently published
    generation, or None when any precondition fails: no published
    generation, no contributions stored for it, or its snapshot does not
    load. Returning None means "take the full path", never an error.
    """
    gid = store.current_id()
    if gid is None:
        return None
    slim = contributions.load(gid)
    if slim is None:
        return None
    try:
        snapshot = store.current()
    except Exception:
        return None
    if snapshot is None:
        return None
    return snapshot, slim


def compose_incremental(corpus: LoadedCorpus, results: Mapping,
                        old_snapshot, old_per_doc_slim: Mapping, embedder, *,
                        predicates=None, top_k: int = 6, min_sim: float = 0.55,
                        window: int = 120, db_url: str | None = None,
                        merged: dict | None = None,
                        chunk_embeddings: Mapping | None = None,
                        new_per_doc_slim: Mapping | None = None):
    """Compose a snapshot incrementally from the previous generation.

    Builds the new slim records with the shared builder, rehydrates old
    and new records symmetrically, and calls
    ``generations.incremental_snapshot`` with ``old_embeddings=None``
    (it re-derives old entity embeddings from the rehydrated old
    records). Returns (snapshot, embeddings_out, report) where
    embeddings_out is recomputed with ``stages.stage_embeddings`` over
    the new global mentions + enriched chunks — exactly the full path's
    embedding computation, so materialized vectors match it bit-for-bit
    given the same mentions.
    """
    if merged is None:
        merged = _merge_results(corpus, results)
    vocab_out = stages.VocabularyOutput(entities=list(merged.values()))
    vocab_out.validate()
    global_mentions = stages.stage_mentions(vocab_out, corpus.chunks_all) \
        if vocab_out.entities else stages.MentionsOutput()
    if new_per_doc_slim is None:
        new_per_doc_slim = build_slim_contributions(
            corpus, results, vocab_out, global_mentions.mentions)
    mentioned_ids = sorted(
        {cid for rec in list(old_per_doc_slim.values()) + list(new_per_doc_slim.values())
         for ids in (rec.get("mentions") or {}).values() for cid in ids})
    if chunk_embeddings is None:
        if db_url is not None:
            chunk_embeddings = fetch_chunk_embeddings(db_url, mentioned_ids)
        else:
            chunk_embeddings = {c.id: c.embedding for c in corpus.chunks_all if c.embedding}
    old_full = rehydrate(old_per_doc_slim, corpus, chunk_embeddings)
    new_full = rehydrate(new_per_doc_slim, corpus, chunk_embeddings)
    enriched = [stages.Chunk(c.id, c.text, tuple(chunk_embeddings.get(c.id, ())))
                for c in corpus.chunks_all]
    snapshot, _delta, report = incremental_snapshot(
        old_snapshot, old_full, new_full, chunks=enriched, embedder=embedder,
        predicates=predicates, top_k=top_k, min_sim=min_sim, window=window,
        old_embeddings=None)
    if not snapshot.entities:
        raise RuntimeError("no usable entities discovered; previous Skein graph preserved")
    embeddings_out = stages.stage_embeddings(global_mentions, enriched)
    if not embeddings_out.embeddings:
        raise RuntimeError("no usable entities discovered; previous Skein graph preserved")
    return snapshot, embeddings_out, report


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def run_build_v2(db_url: str, *, ollama_url: str, embed_model: str, chat_model: str,
                 predicates=None, top_k: int = 6, min_sim: float = 0.55,
                 window: int = 120, state_dir=None, mode: str = "auto",
                 log: Callable[[str], None] = print,
                 extractor=None, embedder=None, corpus: LoadedCorpus | None = None) -> dict:
    if mode not in ("auto", "full"):
        raise ValueError(f"unknown build mode: {mode!r} (expected 'auto' or 'full')")
    build_guard.coverage(build_guard.Vocabulary([], 0, 0))  # policy validation, mirrors v1
    predicates = list(predicates) if predicates else list(core.DEFAULT_PREDICATES)
    state = Path(state_dir) if state_dir is not None else default_state_dir()
    t0 = time.time()
    with build_guard.build_lock(db_url) as lock_conn:
        schema_apply(db_url)
        fp0 = core.fingerprint(db_url)
        log(f"Skein v2 build · fingerprint={fp0}")
        corpus = corpus if corpus is not None else load_corpus(db_url)
        if extractor is None:
            extractor = make_extractor(ollama_url=ollama_url, chat_model=chat_model,
                                       samples_by_doc=corpus.samples, titles=corpus.titles, log=log)
        if embedder is None:
            embedder = make_embedder(ollama_url=ollama_url, embed_model=embed_model)
        manifest = build_manifest(corpus.source_documents)
        cache = ExtractionCache(state / "extraction_cache.sqlite")
        try:
            results, report = extract_with_cache(
                corpus.source_documents, extractor, cache,
                identity_for(chat_model=chat_model, embed_model=embed_model, predicates=predicates))
        finally:
            cache.close()
        log(f"  extraction: {len(report['extracted'])} extracted, "
            f"{len(report['reused'])} reused, {len(report['failed'])} failed")
        merged = _merge_results(corpus, results)
        discovery = build_guard.coverage(build_guard.Vocabulary(
            list(merged.values()), len(corpus.documents), len(report["failed"])))
        # Slim contributions for the whole corpus: cheap (cached results +
        # regex mentions) and built ONCE by the shared builder — the
        # incremental path compares them, and both paths save them.
        vocab_out = stages.VocabularyOutput(entities=list(merged.values()))
        vocab_out.validate()
        global_mentions = stages.stage_mentions(vocab_out, corpus.chunks_all) \
            if vocab_out.entities else stages.MentionsOutput()
        new_slim = build_slim_contributions(corpus, results, vocab_out,
                                            global_mentions.mentions)
        store = GenerationStore(state / "generations")
        contributions = ContributionsStore(state / "contributions.sqlite")
        snapshot = embeddings = None
        incr_report = None
        mode_used = "full"
        try:
            if mode == "auto":
                base = load_incremental_base(store, contributions)
                if base is None:
                    log("  incremental: no usable previous generation/contributions; full build")
                else:
                    old_snapshot, old_slim = base
                    try:
                        snapshot, embeddings, incr_report = compose_incremental(
                            corpus, results, old_snapshot, old_slim, embedder,
                            predicates=predicates, top_k=top_k, min_sim=min_sim,
                            window=window, db_url=db_url, merged=merged,
                            new_per_doc_slim=new_slim)
                        mode_used = "incremental"
                        log(f"  incremental: {len(incr_report['changed_docs'])} changed docs, "
                            f"{len(incr_report['entities_recomputed'])} entities recomputed, "
                            f"{len(incr_report['entities_reused'])} reused")
                    except Exception as exc:
                        snapshot = embeddings = incr_report = None
                        log(f"  incremental failed ({exc}); falling back to full build")
            if snapshot is None:
                snapshot, embeddings = compose_snapshot(
                    corpus, results, embedder, predicates=predicates, top_k=top_k,
                    min_sim=min_sim, window=window, db_url=db_url, merged=merged)
                mode_used = "full"
        finally:
            contributions.close()
        if core.fingerprint(db_url) != fp0:
            raise RuntimeError("corpus changed during build; previous Skein graph preserved; retry build")
        meta = store.stage(snapshot, parent_id=store.current_id(),
                           manifest_fingerprint=manifest.fingerprint,
                           model_versions={"chat": chat_model, "embed": embed_model},
                           config={"top_k": top_k, "min_sim": min_sim, "window": window, "builder": "v2"})
        validation = store.validate_generation(meta["id"])
        if not validation["valid"]:
            raise RuntimeError(
                f"generation {meta['id']} failed validation: {validation['errors']} "
                f"(orphan_relations={validation['orphan_relations']}); "
                "generation left staged, previous Skein graph preserved")
        stats = {
            "n_entities": len(snapshot.entities),
            "n_relations": len(snapshot.relations),
            "builder": "v2",
            "mode": mode_used,
            "generation_id": meta["id"],
            "snapshot_hash": snapshot.content_hash(),
            "discovery": discovery,
            "cache": {"extracted": len(report["extracted"]),
                      "reused": len(report["reused"]),
                      "failed": len(report["failed"])},
            "build_seconds": round(time.time() - t0, 1),
        }
        if incr_report is not None:
            stats["incremental"] = {
                "changed_docs": len(incr_report["changed_docs"]),
                "entities_recomputed": len(incr_report["entities_recomputed"]),
                "entities_reused": len(incr_report["entities_reused"]),
            }
        build_guard.ensure_lock(lock_conn)
        build_row_id = materialize(db_url, snapshot, embeddings, fingerprint=fp0, stats=stats)
        store.publish(meta["id"])
        contributions = ContributionsStore(state / "contributions.sqlite")
        try:
            contributions.save(meta["id"], manifest.fingerprint, new_slim,
                               model_versions={"chat": chat_model, "embed": embed_model})
        finally:
            contributions.close()
        log(f"Skein v2 built in {stats['build_seconds']}s · generation={meta['id']} "
            f"build_row={build_row_id} · mode={mode_used} · "
            f"{stats['n_entities']} entities, {stats['n_relations']} relations")
        return stats
