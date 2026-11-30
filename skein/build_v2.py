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
from skein.core import SYSTEM_VOCAB, _ollama_chat, _ollama_embed, _parse_vocab_response
from skein.generations import GenerationStore
from skein.schema import schema_apply

__all__ = [
    "LoadedDoc", "LoadedCorpus", "load_corpus", "make_extractor",
    "make_embedder", "identity_for", "fetch_chunk_embeddings",
    "compose_snapshot", "materialize", "run_build_v2", "default_state_dir",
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
# Chunk embeddings (same validity filtering as core.compute_entity_embeddings)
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
        n = np.linalg.norm(v.astype(np.float64))
        if n > 0:
            out[int(cid)] = tuple(float(x) for x in (v / n).astype(np.float32))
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
# Runner
# ---------------------------------------------------------------------------

def run_build_v2(db_url: str, *, ollama_url: str, embed_model: str, chat_model: str,
                 predicates=None, top_k: int = 6, min_sim: float = 0.55,
                 window: int = 120, state_dir=None,
                 log: Callable[[str], None] = print,
                 extractor=None, embedder=None, corpus: LoadedCorpus | None = None) -> dict:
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
        snapshot, embeddings = compose_snapshot(
            corpus, results, embedder, predicates=predicates, top_k=top_k,
            min_sim=min_sim, window=window, db_url=db_url, merged=merged)
        if core.fingerprint(db_url) != fp0:
            raise RuntimeError("corpus changed during build; previous Skein graph preserved; retry build")
        store = GenerationStore(state / "generations")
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
            "generation_id": meta["id"],
            "snapshot_hash": snapshot.content_hash(),
            "discovery": discovery,
            "cache": {"extracted": len(report["extracted"]),
                      "reused": len(report["reused"]),
                      "failed": len(report["failed"])},
            "build_seconds": round(time.time() - t0, 1),
        }
        build_guard.ensure_lock(lock_conn)
        build_row_id = materialize(db_url, snapshot, embeddings, fingerprint=fp0, stats=stats)
        store.publish(meta["id"])
        log(f"Skein v2 built in {stats['build_seconds']}s · generation={meta['id']} "
            f"build_row={build_row_id} · {stats['n_entities']} entities, {stats['n_relations']} relations")
        return stats
