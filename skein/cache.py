"""Persistent per-document extraction cache (S-005).

Roadmap: \u00a75.2 persisted extraction fields, \u00a75.3 steps 2-5 (reliable
content manifest, vocabulary reuse, extract only changed documents,
structural validation before accepting), \u00a719 S-005 verification:
"Zero unnecessary re-extract."

Pure Python + stdlib sqlite3 only: no DB server, no network, no new
dependencies. Live services are never touched by this module.

Failure semantics (documented choice): a recorded extraction failure is
stored SEPARATELY from valid results and is NEVER served as a valid
(empty) extraction. ``ExtractionCache.get`` for a failed key returns
``None`` (a miss), exactly as for an unknown key; the failure itself is
visible via ``ExtractionCache.get_error`` / ``has_error`` and in
``stats()["errors"]``. A later run therefore retries the document.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from skein.core import _merge_vocabulary, _normalize_name, _sanitize_entity

__all__ = [
    "ExtractionKey", "IdentityParams", "ExtractionCache", "CachedExtraction",
    "Manifest", "ManifestEntry", "SourceDocument",
    "normalize_chunk_text", "chunk_checksum", "parsing_settings_fingerprint",
    "document_content_hash", "build_manifest", "diff_manifests",
    "plan_extraction", "extract_with_cache", "make_extraction_key",
    "sanitize_entities",
]

# ---------------------------------------------------------------------------
# Content identity helpers
# ---------------------------------------------------------------------------

_WS = re.compile(r"\s+")

def normalize_chunk_text(text: object) -> str:
    """Deterministic chunk-text normalization.

    NFC unicode normalization, CRLF/CR -> LF, all whitespace runs
    collapsed to a single space, ends stripped. Idempotent.
    """
    s = unicodedata.normalize("NFC", str(text))
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return _WS.sub(" ", s).strip()

def chunk_checksum(text: object) -> str:
    """sha256 hex of the normalized chunk text."""
    return hashlib.sha256(normalize_chunk_text(text).encode("utf-8")).hexdigest()

def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)

def parsing_settings_fingerprint(parsing_settings: Any = None) -> str:
    """Stable fingerprint of parsing settings (any JSON-able value/dict)."""
    if parsing_settings is None:
        parsing_settings = {}
    return hashlib.sha256(_canonical_json(parsing_settings).encode("utf-8")).hexdigest()

def _coerce_chunk(chunk: Any) -> tuple[Any, str]:
    if isinstance(chunk, Mapping):
        cid = chunk.get("chunk_id", chunk.get("id"))
        return cid, str(chunk.get("text", ""))
    if isinstance(chunk, (tuple, list)):
        return chunk[0], str(chunk[1]) if len(chunk) > 1 else ""
    return getattr(chunk, "id", getattr(chunk, "chunk_id", None)), str(getattr(chunk, "text", ""))

def document_content_hash(title: Any = "", chunks: Iterable[Any] = (), parsing_settings: Any = None) -> str:
    """Content hash over title + ordered chunk checksums + parsing fingerprint.

    Chunk order matters; chunk ids are included so a renumbering is a
    change. Source revision is deliberately NOT part of this hash: it is
    a separate cache-identity input (see ExtractionKey) and a separate
    manifest-diff signal.
    """
    pairs = []
    for c in chunks or ():
        cid, text = _coerce_chunk(c)
        pairs.append([cid, chunk_checksum(text)])
    payload = {
        "title": unicodedata.normalize("NFC", str(title or "")).strip(),
        "chunks": pairs,
        "parsing": parsing_settings_fingerprint(parsing_settings),
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()

# ---------------------------------------------------------------------------
# Documents / identity
# ---------------------------------------------------------------------------

@dataclass
class SourceDocument:
    """Plain in-memory source-document record used by manifest/cache code."""
    doc_id: Any
    title: str = ""
    source_revision: Any = ""
    chunks: tuple = ()          # tuple of (chunk_id, text)
    parsing_settings: Any = None
    visibility_scope: str = ""

def _coerce_document(doc: Any) -> SourceDocument:
    if isinstance(doc, SourceDocument):
        return doc
    if isinstance(doc, Mapping):
        doc_id = doc.get("doc_id", doc.get("id"))
        title = doc.get("title", "")
        rev = doc.get("source_revision", doc.get("revision", ""))
        chunks = doc.get("chunks", ()) or ()
        settings = doc.get("parsing_settings", doc.get("parsing", doc.get("settings")))
        vis = doc.get("visibility_scope", "") or ""
    elif isinstance(doc, (tuple, list)):
        # (doc_id, title, source_revision, chunks[, parsing_settings])
        doc_id = doc[0]
        title = doc[1] if len(doc) > 1 else ""
        rev = doc[2] if len(doc) > 2 else ""
        chunks = doc[3] if len(doc) > 3 else ()
        settings = doc[4] if len(doc) > 4 else None
        vis = ""
    else:
        doc_id = getattr(doc, "doc_id", getattr(doc, "id", None))
        title = getattr(doc, "title", "")
        rev = getattr(doc, "source_revision", getattr(doc, "revision", ""))
        chunks = getattr(doc, "chunks", ()) or ()
        settings = getattr(doc, "parsing_settings", getattr(doc, "parsing", None))
        vis = getattr(doc, "visibility_scope", "") or ""
    norm_chunks = tuple(_coerce_chunk(c) for c in chunks)
    return SourceDocument(doc_id=doc_id, title=str(title or ""), source_revision=rev,
                          chunks=norm_chunks, parsing_settings=settings, visibility_scope=str(vis))

@dataclass(frozen=True)
class IdentityParams:
    """The version inputs shared by every document in one extraction run."""
    model_name: str = ""
    model_version: str = ""
    prompt_revision: str = ""
    schema_revision: str = ""
    sampling_strategy: str = ""
    visibility_scope: str = ""
    embedding_model_space: str = ""
    predicate_vocab_version: str = ""

_IDENTITY_ALIASES = {
    "model_name": ("model_name", "extractor_model_name", "extractor_model", "model"),
    "model_version": ("model_version", "extractor_model_version", "version"),
    "prompt_revision": ("prompt_revision", "prompt_version"),
    "schema_revision": ("schema_revision", "extraction_schema_revision", "schema_version"),
    "sampling_strategy": ("sampling_strategy", "sampling"),
    "visibility_scope": ("visibility_scope", "visibility"),
    "embedding_model_space": ("embedding_model_space", "embedding_model", "embed_model"),
    "predicate_vocab_version": ("predicate_vocab_version", "predicate_vocabulary_version"),
}

def _resolve_identity(identity: Any = None, overrides: Mapping | None = None) -> IdentityParams:
    if isinstance(identity, IdentityParams) and not overrides:
        return identity
    vals: dict[str, str] = {}
    srcs: list[Mapping] = []
    if isinstance(identity, IdentityParams):
        srcs.append({f: getattr(identity, f) for f in IdentityParams.__dataclass_fields__})
    elif isinstance(identity, Mapping):
        srcs.append(identity)
    elif identity is not None:
        srcs.append({f: getattr(identity, f, "") for f in IdentityParams.__dataclass_fields__})
    if overrides:
        srcs.append(dict(overrides))
    for field_name, aliases in _IDENTITY_ALIASES.items():
        vals[field_name] = ""
        for src in srcs:
            for a in aliases:
                if a in src and src[a] not in (None, ""):
                    vals[field_name] = str(src[a])
    return IdentityParams(**vals)

@dataclass(frozen=True)
class ExtractionKey:
    """ALL cache-identity inputs for one document extraction (roadmap \u00a75.2).

    Any change to any field yields a different ``cache_key()`` and hence
    a cache miss: doc_id, content_hash, source_revision, visibility
    scope, extractor model name + version, prompt revision, extraction
    schema revision, sampling strategy, embedding model space and
    predicate vocabulary version.
    """
    doc_id: Any
    content_hash: str
    source_revision: Any = ""
    model_name: str = ""
    model_version: str = ""
    prompt_revision: str = ""
    schema_revision: str = ""
    sampling_strategy: str = ""
    visibility_scope: str = ""
    embedding_model_space: str = ""
    predicate_vocab_version: str = ""

    # Friendly aliases
    @property
    def extractor_model_name(self) -> str: return self.model_name
    @property
    def extractor_model_version(self) -> str: return self.model_version
    @property
    def extraction_schema_revision(self) -> str: return self.schema_revision

    def to_dict(self) -> dict:
        return {
            "doc_id": str(self.doc_id), "content_hash": str(self.content_hash),
            "source_revision": str(self.source_revision),
            "model_name": self.model_name, "model_version": self.model_version,
            "prompt_revision": self.prompt_revision, "schema_revision": self.schema_revision,
            "sampling_strategy": self.sampling_strategy, "visibility_scope": self.visibility_scope,
            "embedding_model_space": self.embedding_model_space,
            "predicate_vocab_version": self.predicate_vocab_version,
        }
    def cache_key(self) -> str:
        return hashlib.sha256(_canonical_json(self.to_dict()).encode("utf-8")).hexdigest()
    __hash__ = object.__hash__

def make_extraction_key(doc: Any, identity: Any = None, **overrides: Any) -> ExtractionKey:
    """Build an ExtractionKey for a (coercible) document + identity params."""
    d = _coerce_document(doc)
    ident = _resolve_identity(identity, overrides or None)
    ch = document_content_hash(d.title, d.chunks, d.parsing_settings)
    return ExtractionKey(
        doc_id=d.doc_id, content_hash=ch, source_revision=d.source_revision,
        model_name=ident.model_name, model_version=ident.model_version,
        prompt_revision=ident.prompt_revision, schema_revision=ident.schema_revision,
        sampling_strategy=ident.sampling_strategy,
        visibility_scope=d.visibility_scope or ident.visibility_scope,
        embedding_model_space=ident.embedding_model_space,
        predicate_vocab_version=ident.predicate_vocab_version)

def sanitize_entities(entities: Iterable[Any]) -> list[dict]:
    """Sanitize + merge entities exactly as the vocabulary stage does.

    Uses skein.core._sanitize_entity / _merge_vocabulary (imported, not
    copied): invalid records are dropped, aliases merged by normalized
    name, output is in sanitized canonical form.
    """
    vocab: dict = {}
    _merge_vocabulary(vocab, list(entities))
    return list(vocab.values())

def _validate_stored_entities(entities: Any) -> list[dict] | None:
    """Strict read-side validation: every stored entity must already be
    in exact sanitized form (consistent with VocabularyOutput checks)."""
    if not isinstance(entities, list):
        return None
    seen: set[str] = set()
    for e in entities:
        s = _sanitize_entity(e)
        if s is None or s != e:
            return None
        k = _normalize_name(e["name"])
        if k in seen:
            return None
        seen.add(k)
    return entities

# ---------------------------------------------------------------------------
# Persistent cache (stdlib sqlite3)
# ---------------------------------------------------------------------------

@dataclass
class CachedExtraction:
    entities: list[dict]
    evidence_chunk_ids: list[int]

class ExtractionCache:
    """SQLite-backed persistent extraction cache at a caller-supplied path."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if self.path.parent and str(self.path.parent) not in ("", "."):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path))
        self._conn.execute("CREATE TABLE IF NOT EXISTS extractions (cache_key TEXT PRIMARY KEY, doc_id TEXT, content_hash TEXT, payload TEXT NOT NULL)")
        self._conn.execute("CREATE TABLE IF NOT EXISTS errors (cache_key TEXT PRIMARY KEY, doc_id TEXT, error TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 1)")
        self._conn.execute("CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0)")
        for n in ("hits", "misses", "errors"):
            self._conn.execute("INSERT OR IGNORE INTO counters(name, value) VALUES (?, 0)", (n,))
        self._conn.commit()

    # -- internals --
    def _bump(self, name: str) -> None:
        self._conn.execute("UPDATE counters SET value = value + 1 WHERE name = ?", (name,))
        self._conn.commit()
    @staticmethod
    def _key_str(key: Any) -> str:
        if isinstance(key, ExtractionKey):
            return key.cache_key()
        return str(key)
    def close(self) -> None:
        if getattr(self, "_conn", None) is not None:
            self._conn.close(); self._conn = None  # type: ignore[assignment]
    def __enter__(self): return self
    def __exit__(self, *exc): self.close(); return False

    # -- valid results --
    def put(self, key: Any, entities: Iterable[Any], evidence_chunk_ids: Iterable[Any] | None = None) -> list[dict]:
        """Validate + store sanitized entities only. Returns stored entities."""
        if entities is None or isinstance(entities, (str, bytes, Mapping)):
            raise ValueError("entities must be an iterable of entity records")
        clean = sanitize_entities(entities)
        evidence: list[int] = []
        for x in evidence_chunk_ids or ():
            if isinstance(x, bool):
                continue
            try:
                evidence.append(int(x))
            except (TypeError, ValueError):
                continue
        evidence = sorted(set(evidence))
        payload = _canonical_json({"entities": clean, "evidence_chunk_ids": evidence})
        ks = self._key_str(key)
        doc_id = str(key.doc_id) if isinstance(key, ExtractionKey) else ""
        ch = str(key.content_hash) if isinstance(key, ExtractionKey) else ""
        self._conn.execute("INSERT OR REPLACE INTO extractions(cache_key, doc_id, content_hash, payload) VALUES (?,?,?,?)", (ks, doc_id, ch, payload))
        # A success supersedes any recorded failure for the same key.
        self._conn.execute("DELETE FROM errors WHERE cache_key = ?", (ks,))
        self._conn.commit()
        return clean

    def get_entry(self, key: Any) -> CachedExtraction | None:
        ks = self._key_str(key)
        row = self._conn.execute("SELECT payload FROM extractions WHERE cache_key = ?", (ks,)).fetchone()
        if row is None:
            self._bump("misses"); return None
        try:
            data = json.loads(row[0])
            if not isinstance(data, dict):
                raise ValueError("payload not an object")
            entities = _validate_stored_entities(data.get("entities"))
            evidence = data.get("evidence_chunk_ids")
            if entities is None or not isinstance(evidence, list) or any(isinstance(x, bool) or not isinstance(x, int) for x in evidence):
                raise ValueError("payload failed validation")
        except Exception:
            # Corrupt/invalid stored payload = miss, never garbage out.
            self._bump("misses"); return None
        self._bump("hits")
        return CachedExtraction(entities=entities, evidence_chunk_ids=list(evidence))

    def get(self, key: Any) -> list[dict] | None:
        """Cached entities, or None on miss (unknown, failed, or corrupt)."""
        entry = self.get_entry(key)
        return None if entry is None else entry.entities

    # -- errors: stored separately, never served as valid results --
    def record_error(self, key: Any, error: Any) -> None:
        ks = self._key_str(key)
        doc_id = str(key.doc_id) if isinstance(key, ExtractionKey) else ""
        msg = f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else str(error)
        cur = self._conn.execute("SELECT attempts FROM errors WHERE cache_key = ?", (ks,)).fetchone()
        attempts = (cur[0] + 1) if cur else 1
        self._conn.execute("INSERT OR REPLACE INTO errors(cache_key, doc_id, error, attempts) VALUES (?,?,?,?)", (ks, doc_id, msg, attempts))
        self._conn.commit()
        self._bump("errors")

    def get_error(self, key: Any) -> str | None:
        row = self._conn.execute("SELECT error FROM errors WHERE cache_key = ?", (self._key_str(key),)).fetchone()
        return None if row is None else str(row[0])
    def has_error(self, key: Any) -> bool:
        return self.get_error(key) is not None

    def stats(self) -> dict[str, int]:
        rows = dict(self._conn.execute("SELECT name, value FROM counters").fetchall())
        n_err_rows = self._conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0]
        return {"hits": int(rows.get("hits", 0)), "misses": int(rows.get("misses", 0)),
                "errors": int(rows.get("errors", 0)), "error_keys": int(n_err_rows),
                "entries": int(self._conn.execute("SELECT COUNT(*) FROM extractions").fetchone()[0])}

# ---------------------------------------------------------------------------
# Manifest + diff
# ---------------------------------------------------------------------------

@dataclass
class ManifestEntry:
    doc_id: Any
    title: str = ""
    source_revision: Any = ""
    content_hash: str = ""
    chunk_checksums: tuple = ()   # tuple of (chunk_id, checksum) in order
    parsing_fingerprint: str = ""
    visibility_scope: str = ""

@dataclass
class Manifest:
    entries: dict = field(default_factory=dict)  # doc_id -> ManifestEntry
    @property
    def fingerprint(self) -> str:
        payload = [[str(e.doc_id), e.title, str(e.source_revision), e.content_hash, e.parsing_fingerprint, e.visibility_scope,
                    [[c, h] for c, h in e.chunk_checksums]]
                   for e in (self.entries[k] for k in sorted(self.entries, key=lambda x: str(x)))]
        return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
    def doc_ids(self) -> set: return set(self.entries)
    def to_dict(self) -> dict:
        return {"fingerprint": self.fingerprint,
                "entries": {str(k): {"doc_id": e.doc_id, "title": e.title, "source_revision": e.source_revision,
                                     "content_hash": e.content_hash, "parsing_fingerprint": e.parsing_fingerprint,
                                     "chunk_checksums": [[c, h] for c, h in e.chunk_checksums]}
                            for k, e in self.entries.items()}}

def build_manifest(documents: Iterable[Any]) -> Manifest:
    """Reliable content manifest: full per-document content hashes, not
    COUNT/MAX(id) \u2014 detects deletion, in-place edits, retitles, source
    updates and parsing-settings changes."""
    entries: dict = {}
    for raw in documents:
        d = _coerce_document(raw)
        entries[d.doc_id] = ManifestEntry(
            doc_id=d.doc_id, title=d.title, source_revision=d.source_revision,
            content_hash=document_content_hash(d.title, d.chunks, d.parsing_settings),
            chunk_checksums=tuple((cid, chunk_checksum(text)) for cid, text in d.chunks),
            parsing_fingerprint=parsing_settings_fingerprint(d.parsing_settings),
            visibility_scope=d.visibility_scope)
    return Manifest(entries=entries)

def diff_manifests(old: Manifest, new: Manifest) -> dict[str, set]:
    old_ids, new_ids = set(old.entries), set(new.entries)
    changed, unchanged = set(), set()
    for doc_id in old_ids & new_ids:
        a, b = old.entries[doc_id], new.entries[doc_id]
        if (a.content_hash != b.content_hash or a.title != b.title
                or str(a.source_revision) != str(b.source_revision)
                or a.parsing_fingerprint != b.parsing_fingerprint
                or a.visibility_scope != b.visibility_scope):
            changed.add(doc_id)
        else:
            unchanged.add(doc_id)
    return {"added": new_ids - old_ids, "removed": old_ids - new_ids,
            "changed": changed, "unchanged": unchanged}

# ---------------------------------------------------------------------------
# Planning + cached extraction
# ---------------------------------------------------------------------------

def _key_for_entry(entry: ManifestEntry, identity: IdentityParams) -> ExtractionKey:
    return ExtractionKey(doc_id=entry.doc_id, content_hash=entry.content_hash,
                         source_revision=entry.source_revision, model_name=identity.model_name,
                         model_version=identity.model_version, prompt_revision=identity.prompt_revision,
                         schema_revision=identity.schema_revision, sampling_strategy=identity.sampling_strategy,
                         visibility_scope=entry.visibility_scope or identity.visibility_scope,
                         embedding_model_space=identity.embedding_model_space,
                         predicate_vocab_version=identity.predicate_vocab_version)

def plan_extraction(manifest: Manifest, cache: ExtractionCache, identity: Any = None, **overrides: Any):
    """Partition manifest doc ids into (to_extract, reused) by cache lookup
    against CURRENT content hashes + identity inputs. Lists, manifest order."""
    ident = _resolve_identity(identity, overrides or None)
    to_extract, reused = [], []
    for doc_id, entry in manifest.entries.items():
        if cache.get(_key_for_entry(entry, ident)) is not None:
            reused.append(doc_id)
        else:
            to_extract.append(doc_id)
    return to_extract, reused

def extract_with_cache(documents: Iterable[Any], extractor: Callable[[Any], Iterable[Any]],
                       cache: ExtractionCache, identity: Any = None, **overrides: Any):
    """Extract only cache misses; reuse everything else.

    The extractor callable is invoked ONLY for documents whose current
    ExtractionKey misses. Results are validated/sanitized before being
    stored. Extractor failures are recorded via ``record_error`` and are
    NOT cached as valid (empty) results, so a later run retries them.

    Returns (results, report): results maps doc_id -> sanitized entities
    for every successful/reused document; report is
    {"extracted": [...], "reused": [...], "failed": [...]} doc-id lists.
    This is the Phase 3 exit-gate proof: unchanged documents incur no
    redundant model calls.
    """
    ident = _resolve_identity(identity, overrides or None)
    raw_docs = list(documents)
    manifest = build_manifest(raw_docs)
    results: dict[Any, list[dict]] = {}
    extracted, reused, failed = [], [], []
    for raw in raw_docs:
        d = _coerce_document(raw)
        entry = manifest.entries[d.doc_id]
        key = _key_for_entry(entry, ident)
        cached = cache.get(key)
        if cached is not None:
            results[d.doc_id] = cached; reused.append(d.doc_id); continue
        try:
            produced = extractor(raw)
            if produced is None or isinstance(produced, (str, bytes, Mapping)):
                raise ValueError("extractor must return an iterable of entity records")
            produced = list(produced)
        except Exception as exc:
            cache.record_error(key, exc); failed.append(d.doc_id); continue
        stored = cache.put(key, produced, evidence_chunk_ids=[cid for cid, _ in d.chunks])
        results[d.doc_id] = stored; extracted.append(d.doc_id)
    return results, {"extracted": extracted, "reused": reused, "failed": failed}
