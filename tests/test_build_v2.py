"""Skein v2 build runner tests: DB-free, Ollama-free.

The key test is composition parity: build_v2.compose_snapshot must
produce a byte-identical GraphSnapshot (same content_hash) to
stages.run_pure_pipeline on the same fixture inputs.
"""
from __future__ import annotations

import json

import numpy as np
import pytest
from typer.testing import CliRunner

import skein.build_v2 as build_v2
from skein.cache import SourceDocument
from skein.cli import app
from skein.core import SYSTEM_VOCAB, _normalize_name
from skein.stages import Chunk, Document, run_pure_pipeline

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


def stub_extractor(doc):
    return RAW_ENTITIES[doc.id]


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
    """Mirror build_v2.fetch_chunk_embeddings normalization."""
    v = np.array(emb, dtype=np.float32)
    n = np.linalg.norm(v.astype(np.float64))
    return tuple(float(x) for x in (v / n).astype(np.float32))


CHUNK_EMBEDDINGS = {cid: _normalized(emb) for cid, _t, emb in RAW_CHUNKS}
TEXTS = {cid: t for cid, t, _e in RAW_CHUNKS}


def fixture_corpus() -> build_v2.LoadedCorpus:
    docs = []
    for doc_id, chunk_ids in DOC_CHUNKS.items():
        pairs = tuple((cid, TEXTS[cid]) for cid in chunk_ids)
        docs.append(build_v2.LoadedDoc(
            id=doc_id, title=TITLES[doc_id],
            document=Document(doc_id, TITLES[doc_id], "", tuple(chunk_ids)),
            source_document=SourceDocument(doc_id, TITLES[doc_id], "", pairs, None, ""),
            samples=[TEXTS[cid] for cid in chunk_ids],
            chunk_ids=tuple(chunk_ids),
        ))
    return build_v2.LoadedCorpus(
        documents=docs,
        chunks_all=[Chunk(cid, TEXTS[cid], ()) for cid in sorted(TEXTS)],
    )


# ---------------------------------------------------------------------------
# Composition parity (the key test)
# ---------------------------------------------------------------------------

def test_compose_snapshot_parity_with_pure_pipeline():
    corpus = fixture_corpus()
    snapshot, embeddings = build_v2.compose_snapshot(
        corpus, RAW_ENTITIES, stub_embedder, predicates=PREDICATES,
        top_k=2, min_sim=0.55, window=120, db_url=None,
        chunk_embeddings=CHUNK_EMBEDDINGS)
    enriched = [Chunk(cid, TEXTS[cid], CHUNK_EMBEDDINGS[cid]) for cid in sorted(TEXTS)]
    pure = run_pure_pipeline(corpus.stage_documents, enriched, stub_extractor,
                             stub_embedder, predicates=PREDICATES,
                             top_k=2, min_sim=0.55, window=120)
    assert pure.entities, "fixture must produce entities"
    assert pure.relations, "fixture must produce relations"
    assert snapshot == pure
    assert snapshot.content_hash() == pure.content_hash()
    assert snapshot.canonical_json() == pure.canonical_json()
    assert sorted(embeddings.embeddings) == ["asgard", "odin", "thor"]
    assert {e["name"] for e in snapshot.entities} == {"Odin", "Thor", "Asgard"}


def test_compose_snapshot_no_usable_entities_raises():
    corpus = fixture_corpus()
    with pytest.raises(RuntimeError, match="no usable entities"):
        build_v2.compose_snapshot(corpus, {}, stub_embedder, predicates=PREDICATES,
                                  db_url=None, chunk_embeddings={})


# ---------------------------------------------------------------------------
# Extractor
# ---------------------------------------------------------------------------

def test_extractor_prompt_matches_v1_exactly(monkeypatch):
    captured = {}

    def fake_chat(client, url, model, system, user, **kw):
        captured.update(client=client, url=url, model=model, system=system, user=user)
        return json.dumps({"entities": [{"name": "Odin", "kind": "deity", "aliases": []}]})

    monkeypatch.setattr(build_v2, "_ollama_chat", fake_chat)
    extractor = build_v2.make_extractor(
        ollama_url="http://ollama", chat_model="chat-x",
        samples_by_doc={1: ["alpha", "beta"]}, titles={1: "Doc One"})
    out = extractor(SourceDocument(1, "Doc One", "", ((1, "alpha"),), None, ""))
    assert captured["system"] == SYSTEM_VOCAB
    assert captured["user"] == "Document title: Doc One\n\nExcerpts:\n\nalpha\n\n---\n\nbeta\n\nJSON:"
    assert captured["url"] == "http://ollama" and captured["model"] == "chat-x"
    assert out == [{"name": "Odin", "kind": "deity", "aliases": []}]
    # Mapping raw documents resolve via "id" too.
    out2 = extractor({"id": 1})
    assert out2 == out


def test_extractor_no_samples_raises(monkeypatch):
    monkeypatch.setattr(build_v2, "_ollama_chat", lambda *a, **k: "{}")
    extractor = build_v2.make_extractor(
        ollama_url="http://ollama", chat_model="chat-x",
        samples_by_doc={1: ["alpha"]}, titles={1: "Doc One"})
    with pytest.raises(ValueError):
        extractor(SourceDocument(99, "Nope", "", (), None, ""))
    with pytest.raises(ValueError):
        extractor({"doc_id": 42})


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------

def test_identity_for_stable_and_predicate_sensitive():
    a = build_v2.identity_for(chat_model="c", embed_model="e", predicates=PREDICATES)
    b = build_v2.identity_for(chat_model="c", embed_model="e", predicates=list(PREDICATES))
    assert a == b
    assert a.model_name == "c" and a.embedding_model_space == "e"
    assert a.sampling_strategy == "6x1800-mod7" and a.schema_revision == "sanitize-v1"
    assert len(a.prompt_revision) == 12 and len(a.predicate_vocab_version) == 12
    c = build_v2.identity_for(chat_model="c", embed_model="e", predicates=["ruled"])
    assert c.predicate_vocab_version != a.predicate_vocab_version
    assert c.prompt_revision == a.prompt_revision


# ---------------------------------------------------------------------------
# Materialize with a fake cursor/connection
# ---------------------------------------------------------------------------

class FakeCursor:
    def __init__(self):
        self.calls = []          # (sql, params)
        self.many_calls = []     # (sql, rows)
        self._next_id = 100
        self._last_id = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        if "RETURNING id" in sql:
            self._next_id += 1
            self._last_id = self._next_id

    def executemany(self, sql, rows):
        self.many_calls.append((sql, [tuple(r) for r in rows]))

    def fetchone(self):
        return (self._last_id,)


class FakeConn:
    def __init__(self):
        self.cur = FakeCursor()
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self.cur

    def commit(self):
        self.committed = True


def _fixture_snapshot_and_embeddings():
    corpus = fixture_corpus()
    snapshot, embeddings = build_v2.compose_snapshot(
        corpus, RAW_ENTITIES, stub_embedder, predicates=PREDICATES,
        top_k=2, min_sim=0.55, window=120, db_url=None,
        chunk_embeddings=CHUNK_EMBEDDINGS)
    return snapshot, embeddings


def test_materialize_with_fake_connection(monkeypatch):
    snapshot, embeddings = _fixture_snapshot_and_embeddings()
    conn = FakeConn()
    monkeypatch.setattr(build_v2.core, "_connect", lambda url: conn)
    monkeypatch.setattr(build_v2, "register_vector", lambda c: None)
    stats = {"n_entities": len(snapshot.entities), "builder": "v2"}
    build_id = build_v2.materialize("fake://db", snapshot, embeddings,
                                    fingerprint="fp0", stats=stats)
    assert conn.committed
    cur = conn.cur
    deletes = [sql for sql, _ in cur.calls if sql.startswith("DELETE")]
    assert deletes == ["DELETE FROM skein_relations",
                       "DELETE FROM skein_entity_chunks",
                       "DELETE FROM skein_entities"]
    build_inserts = [(sql, p) for sql, p in cur.calls if "INSERT INTO skein_build" in sql]
    assert len(build_inserts) == 1
    assert build_inserts[0][1][0] == "fp0"
    assert json.loads(build_inserts[0][1][1]) == stats
    assert build_id == cur._last_id
    # Entity inserts: name_norm is the normalized name and the embedding
    # aligns with the vector stored under that normalized key.
    ent_inserts = [(sql, p) for sql, p in cur.calls if "INSERT INTO skein_entities" in sql]
    assert len(ent_inserts) == len(snapshot.entities)
    id_for_name = {}
    next_id = 100
    for (sql, params), ent in zip(ent_inserts, snapshot.entities):
        next_id += 1
        id_for_name[ent["name"]] = next_id
        name, name_norm, kind, mentions, vector = params
        assert name == ent["name"] and kind == ent["kind"] and mentions == ent["mentions"]
        assert name_norm == _normalize_name(name)
        expected = np.asarray(embeddings.embeddings[name_norm], dtype=np.float32)
        assert vector.dtype == np.float32
        assert np.allclose(np.asarray(vector, dtype=np.float32), expected)
    # Entity-chunk links resolve through the name->id map.
    link_sql = [sql for sql, _ in cur.many_calls if "skein_entity_chunks" in sql]
    assert len(link_sql) == 1
    link_rows = [rows for sql, rows in cur.many_calls if "skein_entity_chunks" in sql][0]
    expected_links = {(id_for_name[name], cid)
                      for name, cids in snapshot.entity_chunks.items() for cid in cids}
    assert set(link_rows) == expected_links
    # Relations resolve both endpoints through the name->id map.
    rel_rows = [rows for sql, rows in cur.many_calls if "skein_relations" in sql][0]
    assert len(rel_rows) == len(snapshot.relations)
    for row, rel in zip(rel_rows, snapshot.relations):
        assert row[0] == id_for_name[rel["subject"]]
        assert row[1] == rel["predicate"]
        assert row[2] == id_for_name[rel["object"]]
        assert row[3] == pytest.approx(float(rel["sim"]))
        assert list(row[4]) == list(rel["evidence"])


def test_materialize_with_cursor_directly():
    snapshot, embeddings = _fixture_snapshot_and_embeddings()
    cur = FakeCursor()
    build_id = build_v2._materialize_with_cursor(
        cur, snapshot, embeddings, fingerprint="fpX", stats={"a": 1})
    assert isinstance(build_id, int)
    assert [sql for sql, _ in cur.calls if sql.startswith("DELETE")][0] == "DELETE FROM skein_relations"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

runner = CliRunner()


def test_cli_build_v2_help():
    result = runner.invoke(app, ["build-v2", "--help"])
    assert result.exit_code == 0
    assert "--state-dir" in result.output


def test_cli_build_v2_missing_env_exits_1(monkeypatch):
    for key in ("SKEIN_DB_URL", "SKEIN_OLLAMA_URL", "SKEIN_EMBED_MODEL", "SKEIN_CHAT_MODEL"):
        monkeypatch.delenv(key, raising=False)
    result = runner.invoke(app, ["build-v2"])
    assert result.exit_code == 1
