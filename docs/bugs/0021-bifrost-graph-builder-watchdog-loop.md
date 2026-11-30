# Bug 0021: Graph-builder watchdog kill–respawn loop (Bifröst)

Discovered: 2026-11-30, live on purplelongship (reported by Volmarr ~02:07 EST:
"all the cpu cores of the old laptop are maxed"). Status: **RESOLVED** — loop
killed by hand, watchdog fixed properly, fix verified by the full test suite
and by a live full-corpus build. Filed by Yrsa Freydisdottir, 2026-11-30.
This report is filed in every second-brain repository (ingest-viewer —
canonical — skein-kg, skry-kg) and as a plain copy in the non-repository
feeder directories (blog-ingest, github-ingest), so the whole system carries
the record.

---

## 1. Summary

On the evening of 2026-11-29 into the morning of 2026-11-30, Bifröst's
knowledge-graph builder fell into an unbounded **kill–respawn loop**. The
viewer (bifrost.service, `~/ai/ingest-viewer`) spawns `graph_builder.py` to
rebuild the cached chunk graph whenever the corpus fingerprint changes. The
build's UMAP projection stage — a single silent computation over the whole
corpus — had grown past the 600-second silence limit of the subprocess
watchdog added in docs/bugs/0017. The watchdog therefore killed healthy,
still-computing builds as "stalled", and the viewer's recovery loop
respawned them from zero, forever. Each attempt pinned every CPU core of
the laptop (≈1,250–1,350% CPU, load average ≈16) for its ~10-minute life.
The current graph could never finish; the viewer kept serving the last
good graph, built 2026-11-29 19:00 for 118,875 chunks, while the corpus
stood at 118,896.

This was **not** the GPU link layout: that is a separate path. The graph
build is CPU work by design — UMAP, HDBSCAN and numpy in a subprocess, so
it cannot GIL-block the viewer's request handlers (graph_builder.py's own
docstring). The GPU sat idle while the CPU burned; that asymmetry is what
Volmarr spotted.

## 2. Evidence and timeline (all times EST, 2026-11-30 unless noted)

From bifrost.service's journal and `.cache/build_status_*.json`:

| Time | Event |
|---|---|
| 2026-11-29 15:22 | Build for fp `v3_118854_118854` |
| 2026-11-29 18:19 | Build for fp `v3_118863_118863` |
| 2026-11-29 19:00 | Build for fp `v3_118875_118875` completes — `graph_v3_118875_118875.json`, 91,086,330 B. **Last good graph.** |
| 2026-11-29 19:59 | Build for fp `v3_118886_118886` ends `superseded` — corpus changed mid-build |
| ~01:41 | Build for fp `v3_118896_118896` (pid 1629834) spawned (inferred from the 614 s kill rule) |
| 01:51:28 | Watchdog: "graph_builder stalled (no status update for 614s) — killed pid=1629834" |
| 01:51:58 | Recovery respawns pid=1633398, same fingerprint |
| 02:02:29 | Watchdog kills pid=1633398 (614 s of silence again) |
| 02:02:59 | Recovery respawns pid=1635813, same fingerprint |
| 02:03–02:10 | Status file frozen at stage "UMAP projection (118896 chunks)", progress 0.08, while the process runs at ~1,350% CPU |
| ~02:07 | Volmarr reports all cores maxed; Yrsa identifies the builder live |
| ~02:12 | Yrsa stops bifrost.service and kills the builder — **loop stopped** |
| ~02:15 | Fix deployed; service restarted; patched builder (pid 1640261) spawns with heartbeat live |
| 02:33 | Survival verified live: the patched build stands at 1,057 s in the UMAP stage — same pid, heartbeat seconds old, `stall_kills: 0` — past the 600 s mark that killed all three predecessors |
| 02:55:08 | **Build completes**: `graph_v3_118896_118896.json` written, 91,066,917 B; status stage `done`, progress 1.0, `stall_kills: 0`. Total run 39 min 40 s in one process; laptop load falls to ~0.1 |

Corpus at incident: **118,896 chunks / 5,863 documents** (pgvector store).
The fingerprint is `v3_<chunks>_<chunks>` — any ingest that changes the
chunk count changes the fingerprint and invalidates the whole graph cache.

## 3. The parts involved (the second brain, as it stands on purplelongship)

- **ingest-viewer** (this repo) — the Bifröst 3D knowledge-graph viewer
  (bifrost.service), the graph builder subprocess, and the inbox ingest
  watcher (ingest-watcher.service, running `scripts/watch_inbox.py` from
  this repo's `ingest/` project). The bug and the fix live here.
- **skein-kg** — the Skein knowledge-graph engine (entity graph; the same
  builder subprocess builds it with the `entity` argument, supervised by
  the viewer's `_check_entity_layout`).
- **skry-kg** — Skry, the search/query engine over the same store.
- **blog-ingest**, **github-ingest** (plain directories, not git repos) —
  the 30-minute timer-driven feeders (blog-ingest.timer,
  github-ingest.timer) whose steady trickle of new chunks kept changing
  the fingerprint through the evening: 118,854 → 118,863 → 118,875 →
  118,886 → 118,896.
- The **pgvector knowledge store** itself (Postgres, `knowledge` database)
  — read by the builder; not at fault.

## 4. Root cause — a chain of five links, every one necessary

1. **Whole-cache invalidation.** The graph cache is keyed by a corpus
   fingerprint. Any change — even +10 chunks in 118,896 — invalidates the
   entire graph and demands a full rebuild. There is no incremental path.
2. **Silent long stages.** `build_graph` reports progress only at stage
   boundaries. The UMAP projection over the full corpus is one stage: no
   callbacks, no intermediate status writes, however long it runs.
3. **A watchdog that could not tell slow from dead.** docs/bugs/0017's
   watchdog equates "status file untouched for `VIEWER_BUILD_STALL_AFTER_SEC`
   (default 600) seconds" with "stalled". When the corpus was smaller, the
   UMAP stage finished inside 600 s and the rule was harmless. Corpus
   growth pushed the stage's silent runtime past the threshold — a
   threshold crossing, not a code change, armed the bug.
4. **Unconditional automatic respawn.** The recovery loop (30 s tick,
   `VIEWER_BUILD_RETRY_DELAY` 120 s) respawns any missing/stale build with
   no memory of previous kills: no counter, no growing backoff, no circuit
   breaker. A kill therefore *guaranteed* a fresh attempt at the same
   impossible task.
5. **Net effect.** Kill → respawn → 600 s of all-core UMAP → kill, in
   ~11-minute cycles, indefinitely. CPU pinned, graph never landing, and
   nothing in the status surface able to say "this has already failed
   three times" — the status file was rewritten fresh at every spawn.

Contributing condition: the sibling supervisor for the entity layout
(`_check_entity_layout`) used the same mtime rule with only a 120 s
cooldown, so the entity graph carried the identical latent flaw.

## 5. The fix (banked in ingest-viewer, this date)

Principle: **separate liveness from progress, and make runaway loops
structurally impossible.**

1. **Builder heartbeat** (`graph_builder.py`). A daemon thread rewrites the
   status file every 20 s (`HEARTBEAT_SEC`) for the whole life of the
   build, so the file's mtime — the watchdog's original signal — now means
   what 0017 always intended: the process is alive. Writes are serialized
   under a lock shared with the progress callback (previously the two
   writers could interleave read-modify-write cycles). Every stage change
   also records `stage_since` (epoch seconds), and a successful build
   resets `stall_kills` to 0.
2. **Two-tier watchdog** (`viewer.py`, `_watchdog_check`). Tier 1
   (unchanged threshold): no heartbeat for 600 s → the process is dead or
   wedged whole → kill. Tier 2 (new): a live heartbeat whose current stage
   has run longer than `VIEWER_BUILD_STAGE_CEILING_SEC` (default 3600 s)
   → wedged in that stage → kill. Every watchdog kill increments
   `stall_kills` in the persisted status.
3. **Loop guard / circuit breaker** (`viewer.py`, `kick_off_build`).
   `stall_kills` rides in the status file, so it survives respawns *and*
   viewer restarts. At `VIEWER_BUILD_MAX_STALL_KILLS` (default 2)
   automatic respawn stops: the status is set to stage `loop-guard` with
   the reason, and only a forced build (POST /api/graph/build — a human
   hand) resets the count and retries.
4. **Entity parity** (`viewer.py`, `_check_entity_layout`). The entity
   layout supervisor now applies the same two-tier rule; the entity
   builder is the same subprocess and heartbeats the same way.

New tunables (all environment, defaults in parentheses):
`VIEWER_BUILD_STAGE_CEILING_SEC` (3600), `VIEWER_BUILD_MAX_STALL_KILLS`
(2). The 0017 tunable `VIEWER_BUILD_STALL_AFTER_SEC` (600) is unchanged
in meaning and default — it now measures heartbeat silence, as intended.

Pre-fix copies of both files are kept outside the repo at
`~/ai/backups-watchdog-2026-11-30/` on purplelongship.

## 6. Verification

- `py_compile` clean on both patched files.
- Full test suite: **123 passed, 4 skipped** (targeted invariant +
  resilience files: 27 passed) — run on purplelongship against the
  patched tree, 2026-11-30.
- Live proof: bifrost.service restarted on the patched code; the builder
  for the incident fingerprint `v3_118896_118896` ran with `heartbeat_at`
  advancing every ~20 s and `stall_kills: 0`, passed the 600 s mark in the
  UMAP stage that killed all three of its predecessors, advanced through
  clustering and edge computation, and completed at 02:55:08 EST —
  `graph_v3_118896_118896.json`, 91,066,917 B, stage `done`.

## 7. Recommendations (recorded, not implemented)

1. **Incremental graph updates.** A +10-chunk ingest should not re-project
   118,896 points. Even a cheap version — reuse the previous embedding
   layout and project only new chunks into it — removes the whole class.
2. **Rebuild debounce.** Coalesce fingerprint changes over a quiet window
   (e.g. build at most once per N minutes, for the latest fingerprint) so
   ingest bursts stop superseding builds mid-flight (cf. the 19:59
   `superseded` build).
3. **Real progress inside long stages.** Chunked projection with a status
   write per block would let the UI show honest UMAP progress and let the
   stage ceiling shrink toward the true wedge bound.
4. **Bound the blast radius.** The builder already `nice(5)`s itself; a
   `CPUQuota` on bifrost.service would keep any future build pathology
   from taking the whole laptop.
5. **Surface loop-guard trips.** A `loop-guard` status is logged at
   WARNING; if it ever trips again it should also be visible in the
   viewer's health surface, not only in the journal.
6. **Carry the pattern.** Any future long-stage subprocess in this system
   should be born with a heartbeat + stage clock + kill counter, not have
   them retrofitted by an incident.

## 8. Lessons

- A watchdog threshold is a bet about how long honest work stays silent.
  When the workload grows, the bet expires quietly and the watchdog
  becomes the fault. Liveness must be signalled, not inferred from
  progress.
- Automatic retry without memory is a loop waiting for a cause. Every
  respawn path needs a kill counter and a breaker.
- The system's own records caught this: the journal named every kill and
  spawn, and the status files preserved the frozen stage. The diagnosis
  took minutes because the evidence was already on disk.
