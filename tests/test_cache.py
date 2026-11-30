"""S-005 persistent per-document extraction cache tests.

Pure Python, pytest, tmp_path sqlite files, counting stub extractor.
No DB server, no Ollama, no network.
Verification target (roadmap \u00a719 S-005): zero unnecessary re-extract.
"""
from __future__ import annotations

import sqlite3

import pytest

from skein.cache import (
    ExtractionCache, ExtractionKey, IdentityParams, SourceDocument,
    build_manifest, chunk_checksum, diff_manifests, document_content_hash,
    extract_with_cache, make_extraction_key, normalize_chunk_text,
    plan_extraction,
)

IDENT = IdentityParams(model_name="stub-llm", model_version="1.0",
                       prompt_revision="p1", schema_revision="s1",
                       sampling_strategy="greedy")

def make_docs():
    return [
        SourceDocument(1, "Odin Tale", "r1", ((1, "Odin ruled Asgard."), (2, "Odin spoke.")), {"chunk_chars": 500}),
        SourceDocument(2, "Thor Tale", "r1", ((3, "Thor hurled the hammer."),), {"chunk_chars": 500}),
        SourceDocument(3, "Freyja Tale", "r1", ((4, "Freyja rode to battle."),), {"chunk_chars": 500}),
        SourceDocument(4, "Loki Tale", "r1", ((5, "Loki shifted shape."),), {"chunk_chars": 500}),
    ]

NAMES = {1: "Odin", 2: "Thor", 3: "Freyja", 4: "Loki", 5: "Baldr"}

class CountingExtractor:
    def __init__(self, fail_ids=()):
        self.calls = []
        self.fail_ids = set(fail_ids)
    def __call__(self, doc):
        doc_id = doc.doc_id if hasattr(doc, "doc_id") else doc["doc_id"]
        self.calls.append(doc_id)
        if doc_id in self.fail_ids:
            raise RuntimeError(f"boom for {doc_id}")
        return [{"name": NAMES[doc_id], "kind": "deity", "aliases": []}]

@pytest.fixture()
def cache(tmp_path):
    c = ExtractionCache(tmp_path / "cache.sqlite3")
    yield c
    c.close()

# --- identity helpers -------------------------------------------------------

def test_normalize_and_checksum_deterministic():
    assert normalize_chunk_text("  Odin\r\n  ruled   Asgard. ") == "Odin ruled Asgard."
    assert normalize_chunk_text("a\tb") == "a b"
    assert chunk_checksum("Odin  ruled") == chunk_checksum(" Odin ruled ")
    assert chunk_checksum("Odin ruled") != chunk_checksum("Odin rules")
    assert len(chunk_checksum("x")) == 64

def test_document_content_hash_inputs():
    chunks = [(1, "one"), (2, "two")]
    base = document_content_hash("T", chunks, {"n": 1})
    assert base == document_content_hash("T", [(1, " one "), (2, "two")], {"n": 1})
    assert base != document_content_hash("T2", chunks, {"n": 1})          # retitle
    assert base != document_content_hash("T", [(1, "one"), (2, "TWO")], {"n": 1})  # edit
    assert base != document_content_hash("T", [(2, "two"), (1, "one")], {"n": 1})  # reorder
    assert base != document_content_hash("T", chunks, {"n": 2})           # parsing change

def test_extraction_key_any_identity_change_is_different():
    doc = make_docs()[0]
    k = make_extraction_key(doc, IDENT)
    assert make_extraction_key(doc, IDENT).cache_key() == k.cache_key()
    variants = [
        IdentityParams(model_name="other", model_version="1.0", prompt_revision="p1", schema_revision="s1", sampling_strategy="greedy"),
        IdentityParams(model_name="stub-llm", model_version="2.0", prompt_revision="p1", schema_revision="s1", sampling_strategy="greedy"),
        IdentityParams(model_name="stub-llm", model_version="1.0", prompt_revision="p2", schema_revision="s1", sampling_strategy="greedy"),
        IdentityParams(model_name="stub-llm", model_version="1.0", prompt_revision="p1", schema_revision="s2", sampling_strategy="greedy"),
        IdentityParams(model_name="stub-llm", model_version="1.0", prompt_revision="p1", schema_revision="s1", sampling_strategy="sample"),
    ]
    for v in variants:
        assert make_extraction_key(doc, v).cache_key() != k.cache_key()

# --- THE verification: zero unnecessary re-extract --------------------------

def test_zero_unnecessary_reextract(cache):
    docs = make_docs()
    ex = CountingExtractor()
    results1, report1 = extract_with_cache(docs, ex, cache, IDENT)
    assert ex.calls == [1, 2, 3, 4]                      # once per doc
    assert report1 == {"extracted": [1, 2, 3, 4], "reused": [], "failed": []}
    # Second run, unchanged: extractor called ZERO additional times.
    results2, report2 = extract_with_cache(docs, ex, cache, IDENT)
    assert ex.calls == [1, 2, 3, 4]
    assert report2 == {"extracted": [], "reused": [1, 2, 3, 4], "failed": []}
    assert results2 == results1
    assert cache.stats()["hits"] >= 4

def test_edit_retitle_revision_and_identity_changes(cache):
    docs = make_docs()
    ex = CountingExtractor()
    extract_with_cache(docs, ex, cache, IDENT)
    assert len(ex.calls) == 4
    # In-place chunk text edit -> exactly that doc re-extracts.
    edited = make_docs(); edited[1] = SourceDocument(2, "Thor Tale", "r1", ((3, "Thor hurled Mjolnir."),), {"chunk_chars": 500})
    _, rep = extract_with_cache(edited, ex, cache, IDENT)
    assert rep["extracted"] == [2] and sorted(rep["reused"]) == [1, 3, 4]
    # Retitle -> re-extract that doc only (against edited baseline).
    retitled = list(edited); retitled[0] = SourceDocument(1, "Odin Retitled", "r1", edited[0].chunks, {"chunk_chars": 500})
    _, rep = extract_with_cache(retitled, ex, cache, IDENT)
    assert rep["extracted"] == [1]
    # Source revision bump -> re-extract that doc only.
    bumped = list(retitled); bumped[2] = SourceDocument(3, "Freyja Tale", "r2", retitled[2].chunks, {"chunk_chars": 500})
    _, rep = extract_with_cache(bumped, ex, cache, IDENT)
    assert rep["extracted"] == [3]
    # Parsing-settings change -> re-extract that doc only.
    reparsed = list(bumped); reparsed[3] = SourceDocument(4, "Loki Tale", "r1", bumped[3].chunks, {"chunk_chars": 999})
    _, rep = extract_with_cache(reparsed, ex, cache, IDENT)
    assert rep["extracted"] == [4]
    # Identity change (model version) -> ALL re-extract.
    ident2 = IdentityParams(model_name="stub-llm", model_version="2.0", prompt_revision="p1", schema_revision="s1", sampling_strategy="greedy")
    _, rep = extract_with_cache(reparsed, ex, cache, ident2)
    assert sorted(rep["extracted"]) == [1, 2, 3, 4] and rep["reused"] == []
    # Identity change (prompt revision) -> ALL re-extract again.
    ident3 = IdentityParams(model_name="stub-llm", model_version="2.0", prompt_revision="p9", schema_revision="s1", sampling_strategy="greedy")
    _, rep = extract_with_cache(reparsed, ex, cache, ident3)
    assert sorted(rep["extracted"]) == [1, 2, 3, 4]

# --- manifest diff -----------------------------------------------------------

def test_manifest_diff_add_remove_change():
    docs = make_docs()
    m1 = build_manifest(docs)
    assert len(m1.fingerprint) == 64
    assert build_manifest(make_docs()).fingerprint == m1.fingerprint
    changed_docs = [docs[0],
                    SourceDocument(2, "Thor Tale", "r1", ((3, "Edited text."),), {"chunk_chars": 500}),
                    docs[3],
                    SourceDocument(5, "Baldr Tale", "r1", ((6, "Baldr shone."),), {"chunk_chars": 500})]
    diff = diff_manifests(m1, build_manifest(changed_docs))
    assert diff["added"] == {5}
    assert diff["removed"] == {3}
    assert diff["changed"] == {2}
    assert diff["unchanged"] == {1, 4}
    # Retitle and revision bump also register as changed.
    d2 = diff_manifests(m1, build_manifest([SourceDocument(1, "New Title", "r1", docs[0].chunks, {"chunk_chars": 500}), docs[1], docs[2], docs[3]]))
    assert d2["changed"] == {1}
    d3 = diff_manifests(m1, build_manifest([docs[0], SourceDocument(2, "Thor Tale", "r9", docs[1].chunks, {"chunk_chars": 500}), docs[2], docs[3]]))
    assert d3["changed"] == {2}

def test_add_and_delete_extraction_flow(cache):
    docs = make_docs()
    ex = CountingExtractor()
    extract_with_cache(docs, ex, cache, IDENT)
    subset = docs[:3]  # doc 4 deleted: nothing extracts, rest reused
    _, rep = extract_with_cache(subset, ex, cache, IDENT)
    assert rep["extracted"] == [] and sorted(rep["reused"]) == [1, 2, 3]
    grown = subset + [SourceDocument(5, "Baldr Tale", "r1", ((6, "Baldr shone."),), {"chunk_chars": 500})]
    _, rep = extract_with_cache(grown, ex, cache, IDENT)
    assert rep["extracted"] == [5] and sorted(rep["reused"]) == [1, 2, 3]

def test_plan_extraction_partitions(cache):
    docs = make_docs()
    ex = CountingExtractor()
    extract_with_cache(docs[:2], ex, cache, IDENT)
    to_extract, reused = plan_extraction(build_manifest(docs), cache, IDENT)
    assert sorted(to_extract) == [3, 4] and sorted(reused) == [1, 2]

# --- failure is never cached as valid ---------------------------------------

def test_failure_not_cached_and_retried(cache):
    docs = make_docs()
    ex = CountingExtractor(fail_ids={3})
    results, rep = extract_with_cache(docs, ex, cache, IDENT)
    assert rep["failed"] == [3] and sorted(rep["extracted"]) == [1, 2, 4]
    assert 3 not in results
    key3 = make_extraction_key(docs[2], IDENT)
    assert cache.get(key3) is None            # NOT a valid empty result
    assert cache.has_error(key3)
    assert "boom for 3" in cache.get_error(key3)
    assert cache.stats()["errors"] >= 1
    # Retry run: failing doc is extracted again, good docs stay reused.
    ex2 = CountingExtractor(fail_ids={3})
    calls_before = len(ex2.calls)
    _, rep2 = extract_with_cache(docs, ex2, cache, IDENT)
    assert ex2.calls == [3] and rep2["failed"] == [3] and sorted(rep2["reused"]) == [1, 2, 4]
    assert len(ex2.calls) > calls_before
    # Once the extractor succeeds, the doc caches normally.
    ex3 = CountingExtractor()
    results3, rep3 = extract_with_cache(docs, ex3, cache, IDENT)
    assert ex3.calls == [3] and rep3["extracted"] == [3]
    assert results3[3] == [{"name": "Freyja", "kind": "deity", "aliases": []}]
    assert not cache.has_error(key3)

# --- sanitization / validation ----------------------------------------------

def test_put_sanitizes_and_get_validates(cache):
    key = ExtractionKey(doc_id=1, content_hash="h", model_name="m")
    stored = cache.put(key, [{"name": " Odin ", "kind": "DEITY", "aliases": ["Allfather", "Allfather", 7]},
                             {"name": 5}, {"name": ""}])
    assert stored == [{"name": "Odin", "kind": "deity", "aliases": ["Allfather"]}]
    assert cache.get(key) == stored
    # A legitimately empty extraction is a valid hit, distinct from a miss.
    empty_key = ExtractionKey(doc_id=2, content_hash="h2")
    cache.put(empty_key, [])
    assert cache.get(empty_key) == []
    assert cache.get(ExtractionKey(doc_id=99, content_hash="nope")) is None

def test_corrupt_payload_is_miss_not_garbage(tmp_path):
    path = tmp_path / "c.sqlite3"
    c = ExtractionCache(path)
    key = ExtractionKey(doc_id=1, content_hash="h")
    c.put(key, [{"name": "Odin", "kind": "deity", "aliases": []}])
    assert c.get(key) is not None
    c.close()
    raw = sqlite3.connect(str(path))
    raw.execute("UPDATE extractions SET payload = ? WHERE cache_key = ?", ("{not json", key.cache_key()))
    raw.commit(); raw.close()
    c2 = ExtractionCache(path)
    assert c2.get(key) is None
    # Also: syntactically valid JSON but unsanitized entity = miss.
    raw = sqlite3.connect(str(path))
    raw.execute("UPDATE extractions SET payload = ? WHERE cache_key = ?",
                ('{"entities": [{"name": " Odin ", "kind": "deity", "aliases": []}], "evidence_chunk_ids": []}', key.cache_key()))
    raw.commit(); raw.close()
    assert c2.get(key) is None
    c2.close()

# --- persistence --------------------------------------------------------------

def test_persistence_survives_reopen(tmp_path):
    path = tmp_path / "persist.sqlite3"
    docs = make_docs()
    ex = CountingExtractor()
    c = ExtractionCache(path)
    extract_with_cache(docs, ex, c, IDENT)
    assert ex.calls == [1, 2, 3, 4]
    c.close()
    c2 = ExtractionCache(path)
    results, rep = extract_with_cache(docs, ex, c2, IDENT)
    assert ex.calls == [1, 2, 3, 4]           # zero re-extract after reopen
    assert sorted(rep["reused"]) == [1, 2, 3, 4] and rep["extracted"] == []
    assert results[1] == [{"name": "Odin", "kind": "deity", "aliases": []}]
    c2.close()

def test_dict_documents_supported(cache):
    docs = [{"doc_id": "a", "title": "Doc A", "source_revision": "1",
             "chunks": [{"chunk_id": 1, "text": "Odin ruled."}], "parsing_settings": {"n": 1}}]
    ex = CountingExtractor()
    # dict-shaped extractor path: adapt stub to dict docs
    def dict_extractor(doc):
        ex.calls.append(doc["doc_id"])
        return [{"name": "Odin", "kind": "deity", "aliases": []}]
    results, rep = extract_with_cache(docs, dict_extractor, cache, IDENT)
    assert rep["extracted"] == ["a"] and results["a"][0]["name"] == "Odin"
    _, rep2 = extract_with_cache(docs, dict_extractor, cache, IDENT)
    assert rep2["reused"] == ["a"] and ex.calls == ["a"]
