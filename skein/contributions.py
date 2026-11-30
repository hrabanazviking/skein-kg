"""Slim per-document contributions store for incremental v2 builds.

Slice 2 of the Skein v2 wiring-over campaign. A *contribution record*
(see ``skein.generations``) carries, per document, the entities extracted
from it, the chunks mentioning each entity, and — in its full form — the
chunk texts and chunk embeddings of the corpus. Texts and embeddings are
corpus data: they live in the corpus DB and are rehydrated at use time
(see ``skein.build_v2.rehydrate``). This store therefore persists ONLY
the slim projection of each record:

    {entities: [...], mentions: {key: [chunk ids]}, chunk_ids: [...]}

Chunk texts and chunk embeddings are NEVER written here. Storage is a
single stdlib-sqlite3 file at a caller-supplied path; records are stored
as canonical JSON (sorted keys, compact separators) so a stored payload
is byte-stable for a given record set. Only the newest
``KEEP_GENERATIONS`` generations are retained; older ones are pruned on
every save.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Mapping

__all__ = ["ContributionsStore", "KEEP_GENERATIONS", "slim_record"]

KEEP_GENERATIONS = 4

_SCHEMA = """
CREATE TABLE IF NOT EXISTS contributions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    generation_id TEXT NOT NULL UNIQUE,
    manifest_fingerprint TEXT NOT NULL DEFAULT '',
    model_versions TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    payload TEXT NOT NULL
)
"""


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def slim_record(record: Mapping) -> dict:
    """Project one full/slim contribution record onto its slim shape.

    This is the ONLY shaping applied before storage, and it drops
    ``chunk_texts`` / ``chunk_embeddings`` unconditionally — even if a
    caller hands in full records, the store can never persist them.
    """
    record = record or {}
    mentions = {}
    for k, v in (record.get("mentions") or {}).items():
        mentions[str(k)] = sorted({int(x) for x in v})
    return {
        "entities": [dict(e) for e in (record.get("entities") or [])],
        "mentions": mentions,
        "chunk_ids": sorted({int(x) for x in (record.get("chunk_ids") or [])}),
    }


def _slim_per_doc(per_doc: Mapping) -> dict:
    return {int(doc_id): slim_record(rec) for doc_id, rec in per_doc.items()}


def _payload(per_doc_slim: Mapping) -> str:
    return _canonical({str(doc_id): rec for doc_id, rec in _slim_per_doc(per_doc_slim).items()})


def _restore(payload: str) -> dict:
    raw = json.loads(payload)
    return {int(doc_id): slim_record(rec) for doc_id, rec in raw.items()}


class ContributionsStore:
    """SQLite-backed slim contributions, keyed by generation id."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path))
        self._conn.execute(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # -- writing --
    def save(self, generation_id: str, manifest_fingerprint: str,
             per_doc_slim: Mapping, *, model_versions: Mapping | None = None) -> None:
        """Store the slim records for one generation; prune to the
        newest ``KEEP_GENERATIONS`` generations (by save order)."""
        payload = _payload(per_doc_slim)
        with self._conn:
            self._conn.execute("DELETE FROM contributions WHERE generation_id = ?",
                               (str(generation_id),))
            self._conn.execute(
                "INSERT INTO contributions "
                "(generation_id, manifest_fingerprint, model_versions, created_at, payload) "
                "VALUES (?, ?, ?, ?, ?)",
                (str(generation_id), str(manifest_fingerprint or ""),
                 _canonical(dict(model_versions or {})), time.time(), payload))
            self._conn.execute(
                "DELETE FROM contributions WHERE seq NOT IN "
                "(SELECT seq FROM contributions ORDER BY seq DESC LIMIT ?)",
                (KEEP_GENERATIONS,))

    # -- reading --
    def load(self, generation_id: str) -> dict | None:
        """Slim records for `generation_id` (int doc-id keys), or None."""
        row = self._conn.execute(
            "SELECT payload FROM contributions WHERE generation_id = ?",
            (str(generation_id),)).fetchone()
        return None if row is None else _restore(row[0])

    def generation_ids(self) -> list[str]:
        """Stored generation ids, newest first."""
        return [r[0] for r in self._conn.execute(
            "SELECT generation_id FROM contributions ORDER BY seq DESC")]

    def manifest_fingerprint(self, generation_id: str) -> str | None:
        row = self._conn.execute(
            "SELECT manifest_fingerprint FROM contributions WHERE generation_id = ?",
            (str(generation_id),)).fetchone()
        return None if row is None else row[0]

    def latest_for(self, manifest_fingerprint: str | None = None):
        """Newest stored (generation_id, per_doc_slim) pair, optionally
        restricted to one manifest fingerprint; None when no row matches."""
        if manifest_fingerprint is None:
            row = self._conn.execute(
                "SELECT generation_id, payload FROM contributions "
                "ORDER BY seq DESC LIMIT 1").fetchone()
        else:
            row = self._conn.execute(
                "SELECT generation_id, payload FROM contributions "
                "WHERE manifest_fingerprint = ? ORDER BY seq DESC LIMIT 1",
                (str(manifest_fingerprint),)).fetchone()
        if row is None:
            return None
        return row[0], _restore(row[1])
