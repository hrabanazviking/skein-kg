# Sága's cumulative repository improvement ideas

**Author: Sága | RuneForgeAI Research Skald**

Historical daily review proposals for this repository only. These are research and maintenance suggestions, not approved implementation tasks, completed changes, or test results. Source pins are recorded where the originating report provided them; early editions may not include a pin. Later work may supersede proposals. Zero-idea entries mark the absence of a qualifying new proposal, not an assertion that no improvements exist.

## 2026-12-16

Source pin not recorded in the originating report.

1. _retry: distinguish permanent and transient HTTP errors so bad configurations fail fast; mock 400/503.
2. _ollama_embed: enforce whole-build budget across batches; expire clock in batch two.
3. _normalize_name: canonicalize Unicode to join composed/decomposed names; test both Þórr forms.
4. _sanitize_entity: check aliases after canonicalization; cover empty canonical alias.
5. _merge_vocabulary: retain conflicting alias claims with evidence; test two entities sharing an alias.
6. discover_vocabulary: report sampled and total chunks per document; compare long and short fixtures.
7. find_mentions: benchmark shared multi-pattern search; require identical Unicode/punctuation matches.
8. compute_entity_embeddings: batch unique chunk fetches and count filtered vectors; test invalid vectors and maximum batch.
9. build_edges: define stable ties for equal similarities; compare permuted inputs.
10. _embed_predicate_vocabulary: fingerprint model, dimension and template for cache; invalidate on each change.

## 2026-12-17

Source pin not recorded in the originating report.

1. _validated_embeddings: return a distinct diagnostic for bad response row count versus invalid numeric contents; fixture both.
2. _unit_rows: specify zero rows as rejected or isolated before normalization; verify a matrix with one zero vector cannot corrupt neighboring rows.
3. _parse_vocab_response: expose strict parser errors by stage without embedding raw model output; test malformed JSON and valid JSON with the wrong root separately.
4. _cooccurrence_chunks_per_edge: deduplicate repeated references and expose total distinct supporting chunks; compare duplicate-heavy inputs.
5. _closest_mention_pair_span: rank equal-distance spans by position with an explicit rule; test symmetric mentions.
6. _collect_predicate_spans: record why a source chunk could not produce a span; use a fixture whose persisted mention no longer matches its text.
7. _snap_best_predicates: preserve an undecided outcome in near ties and report the winning margin; test an equal predicate-score matrix.
8. fingerprint: separate content revision and schema revision inputs for diagnosable invalidation; test that either changes a persisted build key.
9. persist: test rollback of partial graph writes on a fixture with an invalid late edge; prior graph should remain visible.
10. neighbors_of: expose whether a display limit truncated a result without changing ranking; compare bounded and unbounded small fixture.

## 2026-12-18

Source pin not recorded in the originating report.

1. In _validated_embeddings report expected versus returned batch dimensions without embedding contents; test a synthetic dimension mismatch.
2. In _unit_rows define zero-vector behavior explicitly; test a mixed normal and zero batch.
3. In _retry pass an injectable sleeper to test exponential spacing deterministically.
4. In _retry tag exhausted versus non-retryable failure, enabling a meaningful CLI summary; test two stub errors.
5. In _ollama_embed preserve input-to-output index provenance for diagnostics; test an incomplete stub batch.
6. In _normalize_name document idempotence and test a decomposed Nordic name round trip.
7. In _entity_regex benchmark caching compiled patterns across chunks; compare equivalent matching on shared fixture text.
8. In _parse_vocab_response include index of a rejected record in strict diagnostics; assert with mixed valid and invalid shapes.
9. In _sanitize_entity assign separate reason codes for absent versus blank names; verify both cases.
10. In _merge_vocabulary expose collisions and merges as separate counts; test two display names sharing a canonical key.

## 2026-12-19

Default branch `main` at [`09a6f55d80ad`](https://github.com/hrabanazviking/skein-kg/tree/09a6f55d80ade0f058c7f16d80e68d2e96d2fa8a); active.

1. In _cooccurrence_chunks_per_edge bound retained example count separately from true occurrence totals; test a densely cooccurring fixture.
2. In _fetch_chunk_texts preserve an explicit missing-ID set for downstream coverage; test a requested ID absent from a stub database.
3. In _closest_mention_pair_span make equal-distance tie selection deterministic; test repeated words at equal distance.
4. In _collect_predicate_spans carry span indexes alongside snippets so later explanations can locate evidence; check two synthetic mentions.
5. In _snap_best_predicates retain the best and runner-up score margins for optional diagnostic output; verify near-ties are identifiable.
6. In build_skein present each completed stage separately in dry-run metadata so users can tell an empty run from an incomplete build; use a mock stage failure.

## 2026-12-20

Default branch `main` at [`09a6f55d80ad`](https://github.com/hrabanazviking/skein-kg/tree/09a6f55d80ade0f058c7f16d80e68d2e96d2fa8a); active.

1. skein/core.py _retry: inject sleeper and validate positive attempt counts for deterministic unit tests; verify exponential intervals for a sequence of mocked transient failures and no wait for permanent errors.
2. skein/core.py _validated_embeddings: verify expected vector width against a caller-supplied schema so differing embedding service configurations fail at the boundary; test a finite but wrong-width matrix.
3. skein/core.py _unit_rows: add regression fixtures for extremely small finite components and already unit-normalized rows so conversion precision changes remain measurable.
4. skein/core.py _merge_vocabulary: expose a stable count for aliases absorbed versus canonical records added, preventing growth diagnostics from treating them alike; replay a synthetic duplicate-name batch.
5. skein/core.py _entity_regex: pin a cross-language word boundary fixture for hyphenated and accented names to make matching changes visible before deployment.
6. `_ollama_chat`: validate that the response envelope contains a string message body and return a provider-format error before vocabulary parsing; test a syntactically valid response with a missing field.
7. `_ollama_embed`: retain validated NumPy batches and concatenate once instead of converting each to nested Python lists; compare shape, dtype, values and peak allocations for 33 and 513 mock vectors.
8. `_validated_embeddings`: distinguish row-count mismatch from a nonfinite coordinate without printing the payload; test one case of each.
9. `_unit_rows`: define the result shape for an empty matrix and reject a mistaken one-dimensional input explicitly; exercise both in an offline fixture.

## 2026-12-21

Default branch `main` at [`09a6f55d80ad`](https://github.com/hrabanazviking/skein-kg/tree/09a6f55d80ade0f058c7f16d80e68d2e96d2fa8a); active.

1. skein/core.py _connect: parse the connection timeout in a named configuration helper with a targeted diagnostic, keeping resolution separate from opening the database; verify malformed environment input without connecting.
2. skein/core.py SkeinBuildStats: add versioned stage result metadata without breaking current flat counts; test compatibility against a fixture that only knows the current four fields.
3. skein/core.py _validated_embeddings: make a normalized failure classification for nonfinite, partial and all-zero payloads, without recording embedding contents; check each synthetic malformed shape.

## 2026-12-22

Default branch `main` at [`09a6f55d80ad`](https://github.com/hrabanazviking/skein-kg/tree/09a6f55d80ade0f058c7f16d80e68d2e96d2fa8a); active.

1. skein/cli.py _predicates: normalize a separator-only override to an explicit invalid configuration rather than confusing empty list with default semantics; compare absent, valid and separator-only synthetic settings.
2. skein/cli.py _predicates: preserve ordering while removing exact duplicate names before sending a custom vocabulary downstream; assert a synthetic repeated-name list gives stable order.
3. skein/cli.py build and build_v2: validate common top-k and window option ranges before opening dependencies, preserving the same input semantics between runner modes; exercise zero, ordinary positive and negative test values.
4. skein/cli.py build and build_v2: introduce a common result presenter for the two independent build paths, ensuring the completion format preserves stage information when present; compare fictional result dictionaries without a database.
5. skein/cli.py stats: obtain all count and top-list queries within one explicitly consistent read snapshot so the report does not mix two graph generations; test a simulated concurrent generation change.
6. skein/cli.py stats: define deterministic secondary ordering for tied top predicates and entity names, yielding repeatable diagnostic output; check equal-count synthetic rows.
7. skein/cli.py neighbors: display the number of additional evidence references beyond the three shown per edge, helping readers understand whether the textual preview is exhaustive; check fictional short and long lists.
8. skein/cli.py stats: add a machine-readable output mode sharing the same result model as the Rich table, making monitoring robust to formatting changes; compare counts, empty lists and tied entries in a fake cursor.

## 2026-12-23

Default branch `main` at [`09a6f55d80ad`](https://github.com/hrabanazviking/skein-kg/tree/09a6f55d80ade0f058c7f16d80e68d2e96d2fa8a); active.

1. skein/core.py _collect_predicate_spans: replace setdefault with a lookup that compiles a pattern only on a cache miss, since the eager default expression currently recompiles before every call. Test identical span output and count actual compilation calls.
2. skein/core.py _closest_mention_pair_span: find nearest nonoverlapping mention pairs via a sorted linear scan instead of all possible pairs, preserving original tie selection. Compare the two reference implementations on randomized small benign strings.
3. skein/core.py fingerprint: incorporate an explicit revision signal for in-place text/content edits, since the count-and-max-ID tuple can remain unchanged. Verify a changed synthetic chunk invalidates an otherwise identical inventory.
4. skein/core.py _build_locked: validate that names, vocabulary rows, keys and embeddings preserve index alignment after missing-embedding filtering; use a small fake corpus where one middle entity lacks a vector.
5. skein/core.py _build_stats: define whether mention count represents the persisted graph or the discovery stage; report both if distinct so removed entities do not inflate graph statistics. Test one filtered entity.
6. skein/core.py persist: publish a stable graph-generation identifier in the build receipt, enabling consumers to distinguish refreshed graphs even when entity IDs have changed. Verify two synthetic builds and their provenance records.

## 2026-12-24

Default branch `main` at [`09a6f55d80ad`](https://github.com/hrabanazviking/skein-kg/tree/09a6f55d80ade0f058c7f16d80e68d2e96d2fa8a); active.

1. skein/build_guard.py coverage: distinguish an unmeasured vocabulary list from measured zero-document coverage, so an absent discovery receipt is not reported as perfect coverage; test plain list and explicit Vocabulary fixtures.
2. skein/build_guard.py Vocabulary: validate total and failed document counts for nonnegative integers and failed no greater than total at construction; test corrupted synthetic count combinations.
3. skein/build_guard.py build_lock: distinguish failed unlock diagnostics from the original build exception, preserving the primary failure while still reporting cleanup status; test a fake cursor whose release fails after a deliberately raised build error.
4. skein/build_guard.py ensure_lock: verify ownership of the expected advisory lock rather than just connection liveness before publishing; test simulated locking session that is live but no longer owns the expected lock.
5. skein/build_guard.py coverage: return the threshold used for the decision together with its measured counts, making differing configured limits interpretable in comparison reports; compare identical discovery metrics under two allowed thresholds.
6. skein/build_guard.py DEFAULTS: load the default configuration through package resources with a validated schema, producing a targeted error if a wheel omits the JSON file; check an inert distribution-content fixture.

## 2026-12-25

Default branch `main` at [`09a6f55d80ad`](https://github.com/hrabanazviking/skein-kg/tree/09a6f55d80ade0f058c7f16d80e68d2e96d2fa8a); active.

1. skein/build_v2.py load_corpus: make per-document sample tie ordering explicit using chunk ID after chunk index, maintaining the same deterministic rule in both v1 and v2 query paths; verify duplicate-index fixture ordering and parity.
2. skein/build_v2.py LoadedCorpus.__post_init__: distinguish explicitly supplied empty maps from omitted maps so test or caller overrides are not silently replaced; check omitted versus intentionally empty metadata fixtures.
3. skein/build_v2.py make_extractor and make_embedder: make the lazily held HTTP client lifetime explicit with a context-managed adapter or injected client ownership, avoiding orphaned clients across builds; verify stub closure on successful and failing requests.
4. skein/build_v2.py identity_for: include a verified model revision where available, rather than relying exclusively on a mutable model name, and distinguish unknown revision honestly; compare cache keys for same name with two synthetic revisions.
5. skein/build_v2.py fetch_chunk_embeddings: return rejected/missing vector counts alongside valid rows for diagnostic use, without substituting zero vectors; test an omitted ID and malformed vector with fake database results.
6. skein/build_v2.py _materialize_with_cursor: validate relationship endpoint and link coverage against the materialization keys before deleting previous rows, improving error localization even though transaction rollback exists; test malformed synthetic snapshots against a recording cursor.
7. skein/build_v2.py load_corpus: evaluate set-based sample selection with window ranking instead of one sampling query per document, preserving exact v1 ordering and excerpt limits; compare results and query count on generated corpora.
8. skein/build_v2.py build_slim_contributions: validate the ownership relation between document chunk IDs and corpus chunk inventory, reporting absent references rather than silently omitting them; test one missing synthetic chunk ID.
9. skein/cli.py stats: add deterministic secondary ordering for equal counts so comparison output is stable across equivalent database plans; use a mock query with ties.

## 2026-12-26

Default branch `main` at [`09a6f55d80ad`](https://github.com/hrabanazviking/skein-kg/tree/09a6f55d80ade0f058c7f16d80e68d2e96d2fa8a); active.

1. skein/generations.py GenerationStore.current_id: represent absent pointer separately from unreadable or malformed pointer rather than returning None for both; compare missing, invalid JSON and legitimate pointer fixtures.
2. skein/generations.py GenerationStore._switch_pointer: treat publication pointer as the authoritative commit and reconcile generation metadata with it after interrupted writes; inject failure after metadata save but before pointer switch in a temporary directory.
3. skein/generations.py GenerationStore._load: validate embedded generation identity against the requested generation filename before trusting the record; test a copied fixture record with another internal ID.
4. skein/generations.py GenerationStore.validate_generation: include dangling evidence explicitly in the validity verdict, not just diagnostic counters, making the contract robust to changes in shared validation; test a synthetic relation whose evidence is outside the endpoint intersection.
5. skein/generations.py _snapshot_from_dict: validate raw types before coercion so malformed stored scalar representations are visible rather than silently rescued; check a synthetic numerical string versus canonical integer fixture.
6. skein/generations.py diff_generations: compare evidence and chunk references using the identical canonical order chosen by graph snapshots, preventing accidental reorder-only changes from becoming content deltas; compare equivalent synthetic records in different sequence order.
7. skein/generations.py GenerationStore.stage: validate that a supplied parent ID references an existing generation or an explicit external ancestry policy, improving rollback diagnostics; test absent, existing and unknown parent identifiers.
8. skein/generations.py _atomic_write: remove abandoned temporary siblings after a failed replacement while preserving the previously published file; verify with a mocked filesystem failure in a disposable directory.

## 2026-12-27

Default branch `main` at [`09a6f55d80ad`](https://github.com/hrabanazviking/skein-kg/tree/09a6f55d80ade0f058c7f16d80e68d2e96d2fa8a); active.

1. skein/cache.py ExtractionKey: remove identity-based object hashing or align it with normalized value equality so equivalent keys behave consistently as mapping members; check two independently constructed equivalent fixture keys.
2. skein/cache.py _canonical_json: define an explicit supported settings-value domain instead of silently stringifying arbitrary objects, keeping cache identity reproducible; compare ordinary JSON settings with a malformed custom object.
3. skein/cache.py _coerce_chunk: validate nonempty tuple/list shapes before field access and return a targeted diagnostic for absent identifiers; check empty, one-field and ordinary fixture tuples.
4. skein/cache.py ExtractionCache.get_entry: expose a separate corrupt-entry counter alongside ordinary cache misses, allowing maintainers to diagnose bad persisted content; compare unknown keys and deliberately malformed temporary rows.
5. skein/cache.py ExtractionCache.put: validate evidence IDs without lossy numeric coercion and document permissible legacy strings, keeping provenance identifiers exact; test integral, fractional and boolean fixture inputs.
6. skein/cache.py ExtractionCache.record_error: increment per-key attempts using transactional database arithmetic rather than separate read and replacement operations, maintaining counts under concurrent writers; test two local mock-cache writers against a temporary database.
7. skein/cache.py ExtractionCache.stats: obtain counters and row counts within a consistent read snapshot rather than expose a mix of concurrent revisions; use an instrumented temporary database with a writer barrier.
8. skein/cache.py ExtractionCache.get_entry: validate evidence uniqueness and canonical ordering on read just as put canonicalizes them, identifying data drift before returning records; test duplicate and unsorted synthetic stored IDs.
9. skein/cache.py ExtractionCache: document and enforce schema version compatibility at open before creating or using tables, supporting clear migration handling; test fresh and intentionally unsupported fixture databases.
10. skein/cache.py normalize_chunk_text: separate unsupported inputs from deliberate empty strings before normalization to avoid identity confusion; compare absent, empty and valid fictional chunk records.

## 2026-12-28

Default branch `main` at [`f68def1344f8`](https://github.com/hrabanazviking/skein-kg/tree/f68def1344f88277f8efc5fec340b4d2b63c2aec); active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: Pinned source modules and cumulative ideas reviewed statically..

1. skein/contributions.py _slim_per_doc: reject document ID collisions introduced by int normalization instead of silently replacing contributions, and validate bool/non-integral IDs; test 1 versus string '1' and distinct valid IDs.
2. skein/contributions.py ContributionsStore.save: validate generation ID nonempty and immutable provenance before replacing a prior record for that ID; test identical replay, conflict and ordinary new generation, reviewing intended replacement semantics.
3. skein/contributions.py slim_record: enforce an allowed entity record projection (not only copying whole entity dict) to ensure incidental text/embedding fields cannot slip into slim persistence; test extra nested fixture fields and ordinary name/kind.
4. skein/contributions.py ContributionsStore.latest_for: offer an optional model-version compatibility constraint in addition to manifest fingerprint to avoid selecting prior incompatible contribution rows; test same manifest across two model fingerprints.
5. skein/stages.py assemble_graph: precompute names in canonical key order once rather than constructing two name lists per predicate edge; check byte-identical canonical graph and larger synthetic graph scaling.

Limitations: Proposal only; no tests executed or code changes. No padding; historical overlap checks applied.

## 2026-12-29

Default branch `main` at [`b5c4c58799d8`](https://github.com/hrabanazviking/skein-kg/tree/b5c4c58799d8ba1d78c561f57943a89408039fd7); active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: skein/stages.py, skein/build_guard.py, skein/cli.py; unrelated live repair excluded.

1. skein/stages.py validate_graph_snapshot: check entity_chunks values contain integer IDs, are unique, and have counts consistent with entity mention semantics before hashing, not merely sorted; test a tiny graph with duplicate and inconsistent references.
2. skein/stages.py validate_predicates_output: require nonnegative edge indices and validate evidence IDs as sorted unique when the canonical contract requires it; test a negative pair and duplicate ID list against a canonical fixture.
3. skein/stages.py stage_embeddings: explicitly validate consistent source vector dimensions before collecting an entity's mean rather than letting np.mean raise an opaque shape error; use two synthetic chunks with incompatible lengths.
4. skein/stages.py stage_embeddings: reject duplicate chunk IDs or require exact equality before dict projection drops a conflicting record, preserving evidence provenance; fixture two IDs with conflicting embeddings and ordinary inputs.
5. skein/stages.py validate_graph_snapshot: reject bool and numeric-string similarities rather than accepting them through float coercion, making canonical JSON/hash identity stable; exercise valid float, true, and string-valued fixtures.
6. skein/stages.py stage_vocabulary: surface per-document extractor failures with typed reason/count metadata while not storing raw text or exceptions containing corpus details; use a fake extractor that fails on one doc and succeeds on two.
7. skein/stages.py validate_graph_snapshot: require every relation evidence field to carry a well-shaped list of existing or explicitly unavailable provenance references instead of just truthiness; test a nonlist and a synthetic dangling chunk reference.
8. skein/stages.py validate_embeddings_output: calculate norm with a stable scaling routine rather than summing raw squares, and classify oversized finite coefficients as invalid unit vectors without overflow; fixture valid unit and huge finite components.
9. skein/stages.py GraphSnapshot.canonical_json: validate strict JSON finite numbers and canonical ordering before hash where the API promises a graph identity, or separate unchecked serialization explicitly; use harmless invalid and canonical graph fixtures.

Limitations: Static proposal-only; no execution or changes. Limited to inspected source and compared cumulative ledger; no padding.


## 2026-12-30

Default branch `main` at [`993f5057e892`](https://github.com/hrabanazviking/skein-kg/tree/993f5057e892f42c78d6a5af0e1d8da0c5c5a754); public, active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: Static source sampling at verified default commit: skein/contributions.py, skein/build_guard.py, skein/schema.py, skein/stages.py. Cumulative SAGA_IDEAS.md read and compared, including prior dated sections. No execution or exhaustive audit.

1. **skein/schema.py infer_embedding_dim** — Compare existing entity schema dimension against inferred chunk dimension before proceeding
   - Payoff: Distinguish migration-needed schema from valid schema
   - Check: Mock mismatching existing and inferred dimensions
2. **skein/schema.py schema_apply** — Validate connect timeout as a finite bounded integer before opening DB
   - Payoff: Clear configuration error
   - Check: Blank, negative, excessive and valid values
3. **skein/schema.py schema_apply** — Provide schema dry-run inspection returning intended version and dimensional requirements without writes
   - Payoff: Safer operator planning
   - Check: Mock existing and absent tables
4. **skein/stages.py _coerce_chunk** — Require integer ID and actual string text rather than silently int/str converting arbitrary input
   - Payoff: Preserve source identity and text validity
   - Check: Bool ID, fractional numeric, null text
5. **skein/stages.py _coerce_doc** — Refuse missing document ID rather than substituting zero
   - Payoff: No collisions of unnamed records
   - Check: Two docs without IDs
6. **skein/stages.py validate_embeddings_output** — Validate tol as finite nonnegative and bounded
   - Payoff: Invalid tolerance cannot accept arbitrary vector norm
   - Check: NaN, negative, zero and valid tolerance
7. **skein/contributions.py ContributionsStore.load** — Include corruption status separate from missing generation by validating decoded object and metadata
   - Payoff: Distinguish damaged records from cache misses
   - Check: Malformed stored JSON fixture
8. **skein/contributions.py ContributionsStore.generation_ids** — Provide explicit stable chronological tie-break for IDs
   - Payoff: Predictable inspection across same-time generations
   - Check: Two equal-time inserted records
9. **skein/contributions.py ContributionsStore.close** — Make closure state explicit and repeated close idempotent
   - Payoff: Robust context cleanup
   - Check: Double close and operation-after-close fixture
10. **skein/stages.py validate_mentions_output** — Reject nonpositive chunk IDs if database contract requires positive IDs, or document permitted sentinel
   - Payoff: Detect impossible provenance keys before publish
   - Check: Zero, negative and valid IDs



## 2026-12-31

Default branch `main` at [`ebf4bf55d028`](https://github.com/hrabanazviking/skein-kg/tree/ebf4bf55d02862a0d15159b8c900b3b74f5eb39e); public, active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: bounded pinned-source sample and cumulative idea-ledger comparison. No execution.

1. **skein/cache.py diff_manifests** — Return field-specific change reasons in a separate diagnostic surface without changing the current set-valued API.
   - Payoff: Explains why an apparently similar document triggers re-extraction.
   - Check: Build pairs differing only in title, parsing fingerprint, revision and visibility, and verify reason mapping.
2. **skein/cache.py plan_extraction** — Add an optional read-only planning mode that does not mutate hit/miss statistics.
   - Payoff: Separates exploratory planning from actual cache-use benchmarks.
   - Check: Snapshot cache stats before and after dry-plan, then compare normal plan behavior.
3. **skein/cache.py extract_with_cache** — Validate unique document IDs in input before matching raw input to manifest entries.
   - Payoff: Avoids ambiguous attribution if input repeats an ID.
   - Check: Use two synthetic documents with duplicate ID but different bodies; require a diagnostic before extractor calls.
4. **skein/cache.py extract_with_cache** — Distinguish extraction callback failure from cache persistence failure in the returned report with a separate status.
   - Payoff: Prevents a storage issue from being misread as an inference problem.
   - Check: Stub successful extractor with failing cache write and separately failing extractor with healthy cache.
5. **skein/cache.py extract_with_cache** — Expose per-document counts of emitted and retained entity records without logging content.
   - Payoff: Allows calibration of sanitization and source-model compatibility.
   - Check: Use fake extractor producing valid and invalid records; compare counts and unchanged usable output.

Coverage note: 5 qualifying public proposals; bounded sample, no code changes or tests executed.


## 2027-01-01

Default branch `main` at [`aa76c8739d92`](https://github.com/hrabanazviking/skein-kg/tree/aa76c8739d92ef6ca2bd515dcbf225733a6c3d0e); public, active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: bounded pinned-source sample and cumulative idea-ledger comparison. No execution.

1. **skein/stages.py run_pure_pipeline** — Differentiate empty-result stages: Emit a typed stage receipt distinguishing no vocabulary, no mentions, and no valid embeddings while retaining empty snapshot contract.
   - Payoff: Diagnose pipeline output gaps.
   - Check: Stub each empty stage separately..
2. **skein/stages.py GraphSnapshot.content_hash** — Document schema-versioned hash identity: Retain current hash API but attach explicit canonical schema identity to comparison receipts.
   - Payoff: Avoid comparing snapshots built under incompatible canonicalization.
   - Check: Two fixture serializers with equal graph data and different version tags..
3. **skein/contributions.py ContributionsStore.latest_for** — Expose explicit match reason: Return separate exact manifest match, no compatible generation, and no stored generations statuses in a nonbreaking diagnostic helper.
   - Payoff: Clear incremental rebuild rationale.
   - Check: Empty store, wrong fingerprint and matching fixture..
4. **skein/schema.py infer_embedding_dim** — Compare observed singleton dimension with declared value: Check one observed actual dimension matches declaration whenever both receipts available rather than only count distinct dimensions.
   - Payoff: More complete schema mismatch diagnosis.
   - Check: Fake metadata dimension 32 and row measurement 64..
5. **skein/schema.py infer_embedding_dim** — Expose validation capability receipt: Record whether a distinct-dimension check succeeded or fallback was unavailable, separate from selected dimension.
   - Payoff: No claim of row-wide verification when unavailable.
   - Check: Stub success, unsupported SQL helper and type-declared dimension..
6. **skein/schema.py schema_apply** — Report schema apply version: Attach schema declaration identifier and selected dimension to explicit completion receipt.
   - Payoff: Reproducible migration records.
   - Check: Fake successful transaction and failed transaction..
7. **skein/build_guard.py build_lock** — Record lock wait outcome timing: Expose acquisition latency and immediate busy status without changing existing lock behavior.
   - Payoff: Troubleshoot competing scheduled builds.
   - Check: Mock immediate true and false lock response..
8. **skein/build_guard.py coverage** — Test exact threshold boundary: Use unrounded threshold comparison in direct boundary fixtures and verify display rounding doesn't change decision.
   - Payoff: Preserve established gate semantics under refactor.
   - Check: Synthetic equal threshold and adjacent above/below cases..

Coverage note: 8 qualifying public proposals; bounded sample, no code changes or tests executed.
