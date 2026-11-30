"""Skein v2 Slice 2 tests: slim contributions store + incremental wiring.

DB-free, Ollama-free. The key test mirrors Slice 1's parity test one
level up: the incremental composition must produce a byte-identical
GraphSnapshot (same content_hash) to Slice 1's full compose_snapshot on
the changed corpus.
"""
from __future__ import annotations

import sqlite3

import numpy as np
import pytest
from typer.testing import CliRunner

import skein.build_v2 as build_v2
from skein.cache import SourceDocument
from skein.cli import app
from skein.contributions import ContributionsStore
from skein.generations import GenerationStore
from skein.stages import Chunk, Document

PREDICATES = ["ruled", "traveled_to", "associated_with"]

RAW_CHUNKS = [
    (1, "Odin ruled Asgard.", (1.0, 0.0, 0.0, 0.0)),
    (2, "Odin traveled to meet Thor.", (0.0, 1.0, 0.0, 0.0)),
    (3, "Thor traveled to Asgard.", (0.0, 0.0, 1.0, 0.0)),
    (4, "Odin alone ponders.", (1.0, 0.0, 0.0, 0.0)),
    (5, "Thor alone waits.", (0.0, 1.0, 0.0, 0.0)),
    (6, "Asgard alone shines.", (0.0, 0.0, 1.0, 0.0)),
    (7, "Loki schemed alone.", (0.0, 0.0, 0.0, 1.0)),
    (8, "Odin and Thor and Asgard together.", (1.0, 0.0, 0.0, 0.0)),
]
DOC_CHUNKS = {1: [1, 2, 3], 2: [4, 5, 6], 3: [7, 8]}
TITLES = {1: "D1", 2: "D2", 3: "D3"}
RAW_ENTITIES = {
    1: [{"name": "Odin", "kind": "deity", "aliases": []},
        {"name": "Asgard", "kind": "place", "aliases": []}],
    2: [{"name": "Odin", "kind": "deity", "aliases": []},
        {"name": "Thor", "kind": "deity", "aliases": []}],
    3: [{"name": "Thor", "kind": "deity", "aliases": []},
        {"name": "Asgard", "kind": "place", "aliases": []},
        {"name": 5}],
}
# Changed corpus: doc 3's chunk 7 text changes and its extraction gains Loki.
TEXTS_V2 = {7: "Loki ruled Asgard."}
RAW_ENTITIES_V2 = {
    **RAW_ENTITIES,
    3: [{"name": "Thor", "kind": "deity", "aliases": []},
        {"name": "Asgard", "kind": "place", "aliases": []},
        {"name": "Loki", "kind": "trickster", "aliases": []}],
}


def stub_embedder(texts):
    out = []
    for t in texts:
        low = t.lower()
        if "ruled" in low:
            out.append([1.0, 0.0, 0.0, 0.0])
        elif "traveled" in low:
            out.append([0.0, 1.0, 0.0, 0.0])
        elif "schemed" in low:
            out.append([0.0, 0.0, 0.0, 1.0])
        else:
            out.append([0.0, 0.0, 1.0, 0.0])
    return out


def _normalized(emb) -> tuple[float, ...]:
    v = np.array(emb, dtype=np.float32)
    n = np.linalg.norm(v.astype(np.float64))
    return tuple(float(x) for x in (v / n).astype(np.float32))


CHUNK_EMBEDDINGS = {cid: _normalized(emb) for cid, _t, emb in RAW_CHUNKS}
TEXTS = {cid: t for cid, t, _e in RAW_CHUNKS}


def fixture_corpus(text_overrides=None) -> build_v2.LoadedCorpus:
    texts = {**TEXTS, **(text_overrides or {})}
    docs = []
    for doc_id, chunk_ids in DOC_CHUNKS.items():
        pairs = tuple((cid, texts[cid]) for cid in chunk_ids)
        docs.append(build_v2.LoadedDoc(
            id=doc_id, title=TITLES[doc_id],
            document=Document(doc_id, TITLES[doc_id], "", tuple(chunk_ids)),
            source_document=SourceDocument(doc_id, TITLES[doc_id], "", pairs, None, ""),
            samples=[texts[cid] for cid in chunk_ids],
            chunk_ids=tuple(chunk_ids),
        ))
    return build_v2.LoadedCorpus(
        documents=docs,
        chunks_all=[Chunk(cid, texts[cid], ()) for cid in sorted(texts)],
    )


def _full(corpus, results):
    return build_v2.compose_snapshot(
        corpus, results, stub_embedder, predicates=PREDICATES,
        top_k=2, min_sim=0.55, window=120, db_url=None,
        chunk_embeddings=CHUNK_EMBEDDINGS)


def _published_base(tmp_path, corpus, results):
    """Full-build snapshot A, publish it, save its slim contributions —
    exactly what run_build_v2 leaves behind after a full build."""
    snapshot_a, _ = _full(corpus, results)
    gen_store = GenerationStore(tmp_path / "generations")
    meta = gen_store.stage(snapshot_a, parent_id=None, manifest_fingerprint="mf-1")
    gen_store.publish(meta["id"])
    contrib = ContributionsStore(tmp_path / "contributions.sqlite")
    slim = build_v2.build_slim_contributions(corpus, results)
    contrib.save(meta["id"], "mf-1", slim, model_versions={"chat": "c", "embed": "e"})
    return gen_store, contrib, snapshot_a, slim


# ---------------------------------------------------------------------------
# Contributions store
# ---------------------------------------------------------------------------

def test_contributions_round_trip(tmp_path):
    corpus = fixture_corpus()
    slim = build_v2.build_slim_contributions(corpus, RAW_ENTITIES)
    store = ContributionsStore(tmp_path / "c.sqlite")
    store.save("gen-1", "mf-1", slim, model_versions={"chat": "c"})
    loaded = store.load("gen-1")
    assert loaded == slim
    assert all(isinstance(k, int) for k in loaded)
    assert store.load("gen-missing") is None
    assert store.manifest_fingerprint("gen-1") == "mf-1"
    gid, latest = store.latest_for("mf-1")
    assert gid == "gen-1" and latest == slim
    assert store.latest_for("mf-other") is None
    store.close()


def test_contributions_payload_is_slim(tmp_path):
    path = tmp_path / "c.sqlite"
    store = ContributionsStore(path)
    full_record = {
        1: {"entities": [{"name": "Odin", "kind": "deity", "aliases": []}],
            "mentions": {"odin": [1]},
            "chunk_embeddings": {1: [0.123456789, 0.0, 0.0]},
            "chunk_texts": {1: "Odin ruled Asgard."},
            "chunk_ids": [1]},
    }
    store.save("gen-1", "mf-1", full_record)
    store.close()
    with sqlite3.connect(str(path)) as conn:
        payload = conn.execute("SELECT payload FROM contributions").fetchone()[0]
    assert "Odin ruled Asgard" not in payload          # no chunk texts
    assert "0.123456789" not in payload                # no embedding vectors
    assert "chunk_texts" not in payload and "chunk_embeddings" not in payload
    loaded = ContributionsStore(path).load("gen-1")
    assert loaded == {1: {"entities": [{"name": "Odin", "kind": "deity", "aliases": []}],
                          "mentions": {"odin": [1]}, "chunk_ids": [1]}}


def test_contributions_prune_keeps_newest_4(tmp_path):
    store = ContributionsStore(tmp_path / "c.sqlite")
    rec = {1: {"entities": [], "mentions": {}, "chunk_ids": [1]}}
    for i in range(5):
        store.save(f"gen-{i}", "mf", rec)
    assert store.generation_ids() == ["gen-4", "gen-3", "gen-2", "gen-1"]
    assert store.load("gen-0") is None
    assert store.load("gen-4") is not None
    store.close()


# ---------------------------------------------------------------------------
# Rehydration scope
# ---------------------------------------------------------------------------

def test_rehydrate_mentioned_only_embeddings():
    corpus = fixture_corpus()
    slim = build_v2.build_slim_contributions(corpus, RAW_ENTITIES)
    full = build_v2.rehydrate(slim, corpus, CHUNK_EMBEDDINGS)
    for doc_id, rec in full.items():
        mentioned = {cid for ids in rec["mentions"].values() for cid in ids}
        assert set(rec["chunk_embeddings"]) == mentioned
        assert set(rec["chunk_texts"]) == set(rec["chunk_ids"])
        assert rec["chunk_texts"][rec["chunk_ids"][0]] == TEXTS[rec["chunk_ids"][0]]


# ---------------------------------------------------------------------------
# Incremental composition
# ---------------------------------------------------------------------------

def test_incremental_equals_full(tmp_path):
    corpus1 = fixture_corpus()
    gen_store, contrib, snapshot_a, _slim = _published_base(tmp_path, corpus1, RAW_ENTITIES)
    base = build_v2.load_incremental_base(gen_store, contrib)
    assert base is not None
    old_snapshot, old_slim = base
    assert old_snapshot.content_hash() == snapshot_a.content_hash()
    corpus2 = fixture_corpus(TEXTS_V2)
    snapshot_b, embeddings_b, report = build_v2.compose_incremental(
        corpus2, RAW_ENTITIES_V2, old_snapshot, old_slim, stub_embedder,
        predicates=PREDICATES, top_k=2, min_sim=0.55, window=120,
        db_url=None, chunk_embeddings=CHUNK_EMBEDDINGS)
    snapshot_b2, embeddings_b2 = _full(corpus2, RAW_ENTITIES_V2)
    assert snapshot_b.content_hash() == snapshot_b2.content_hash()
    assert snapshot_b == snapshot_b2
    assert report["changed_docs"] == [3]
    assert "Loki" in report["entities_recomputed"]
    # Materialize-bound embeddings match the full path's exactly.
    assert sorted(embeddings_b.embeddings) == sorted(embeddings_b2.embeddings)
    for key, vec in embeddings_b2.embeddings.items():
        assert np.allclose(embeddings_b.embeddings[key], vec)
    contrib.close()


def test_incremental_unchanged_corpus(tmp_path):
    corpus = fixture_corpus()
    gen_store, contrib, snapshot_a, _slim = _published_base(tmp_path, corpus, RAW_ENTITIES)
    old_snapshot, old_slim = build_v2.load_incremental_base(gen_store, contrib)
    snapshot_b, _emb, report = build_v2.compose_incremental(
        corpus, RAW_ENTITIES, old_snapshot, old_slim, stub_embedder,
        predicates=PREDICATES, top_k=2, min_sim=0.55, window=120,
        db_url=None, chunk_embeddings=CHUNK_EMBEDDINGS)
    assert snapshot_b.content_hash() == snapshot_a.content_hash()
    assert report["changed_docs"] == []
    assert report["entities_recomputed"] == []
    contrib.close()


# ---------------------------------------------------------------------------
# Fallback preconditions
# ---------------------------------------------------------------------------

def test_incremental_base_none_without_contributions(tmp_path):
    gen_store = GenerationStore(tmp_path / "generations")
    contrib = ContributionsStore(tmp_path / "c.sqlite")
    assert build_v2.load_incremental_base(gen_store, contrib) is None  # nothing published
    corpus = fixture_corpus()
    snapshot_a, _ = _full(corpus, RAW_ENTITIES)
    meta = gen_store.stage(snapshot_a)
    gen_store.publish(meta["id"])
    # Published generation exists, but no contributions were saved for it.
    assert build_v2.load_incremental_base(gen_store, contrib) is None
    contrib.close()


def test_cli_build_v2_mode_option():
    result = CliRunner().invoke(app, ["build-v2", "--help"])
    assert result.exit_code == 0
    assert "--mode" in result.output
