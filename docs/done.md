# Definition of Done — Context Shaper MCP

Every item must be checked before the project is considered complete.

## Core Budget Guarantees

- [ ] `view` output `len(content) <= budget.max_chars` for all inputs (unit test with edge cases: empty dataset, single oversized row, exactly-at-limit).
- [ ] `snapshots.diff` output `len(content) <= budget.max_chars` (unit test).
- [ ] `export` output `len(content) <= budget.max_chars` (unit test).
- [ ] `reserve_chars` is subtracted from `max_chars` before filling content; envelope metadata fits within the reserve.

## Cursor Pagination

- [ ] Cursor is opaque: `base64url(payload_json) + "." + base64url(hmac_sha256(payload_json, secret))`.
- [ ] Forged or modified cursors are rejected with error code `BAD_CURSOR` (unit test).
- [ ] Cursor carries canonical query; when cursor is provided, `select/where/order/format/budget` params are ignored.
- [ ] Concatenating all pages (following `next_cursor` until `null`) reproduces the full result set in order (integration test).
- [ ] HMAC secret loaded from `CS_HMAC_KEY` env var or `CS_HMAC_KEY_FILE`.

## Datasets Tool

- [ ] `datasets.ingest` accepts formats: jsonl, json, csv, tsv, text.
- [ ] `content_encoding` supports: identity, gzip, base64.
- [ ] Payloads exceeding `max_bytes` (default 5 MB) are rejected with `TOO_LARGE` before parsing.
- [ ] Schema inference (string/number/bool/null) is deterministic.
- [ ] `primary_key`: uses provided field if specified; auto-generates `row_id` otherwise.
- [ ] FTS5 index built when `options.fts_fields` is non-empty.
- [ ] `datasets.list`, `datasets.get`, `datasets.stats`, `datasets.delete` all functional.
- [ ] Response includes `next_suggested_call` after ingest.

## View Tool

- [ ] Produces budget-bounded TSV content with header row by default.
- [ ] `where` DSL: supports `and`, `or`, leaf predicates with ops `==`, `!=`, `>`, `>=`, `<`, `<=`, `in`, `~`, `prefix`.
- [ ] `~` operator uses FTS5 match with sanitized/escaped input.
- [ ] Max DSL nesting depth enforced (default 8); deeper queries rejected with `BAD_DSL`.
- [ ] `select` expressions: `field`, `alias:field`, `field:truncate(n)`, `field:lower()`, `field:upper()`, `field:len()`, `field:join(sep)`.
- [ ] Truncation applied before TSV emission.
- [ ] `order` sorts by specified fields and directions.
- [ ] Server chooses page size by fitting rows into `max_chars - reserve_chars`.
- [ ] `view_id` returned and stored; `next_cursor` provided when more rows exist.

## Snapshots Tool

- [ ] `snapshots.create` stores `snapshot_rows(row_id, row_hash)` and computes fingerprint from sorted row hashes.
- [ ] `snapshots.diff` compares two snapshots and produces TSV with fixed leading columns: `op`, `id`, `changed_fields`, then projected `select` fields.
- [ ] `op` values: `ADD`, `DEL`, `MOD`.
- [ ] `MOD` rows include comma-separated `changed_fields` derived from comparing decompressed row JSON (deterministic field ordering).
- [ ] Diff output is cursor-paginated with budget guarantee.
- [ ] `snapshots.list`, `snapshots.get`, `snapshots.delete` all functional.

## Export Tool

- [ ] Export sources: dataset, view, diff, snapshot.
- [ ] Export formats: tsv, yaml, markdown.
- [ ] Markdown `report_table` style outputs a compact table with metadata and stays within budget.
- [ ] Budget-bounded and cursor-paginated when output exceeds budget.

## Envelope & Errors

- [ ] All tools return `{"ok": true, "data": {...}}` on success.
- [ ] All tools return `{"ok": false, "error": {"code": "...", "message": "...", "details": {...}}}` on failure.
- [ ] Error codes limited to: `BAD_REQUEST`, `TOO_LARGE`, `BAD_CURSOR`, `BAD_DSL`, `NOT_FOUND`, `INTERNAL`.
- [ ] No uncaught exceptions surfaced to user.
- [ ] Error messages are short and budget-safe.

## Storage

- [ ] SQLite with WAL mode enabled and `busy_timeout` set.
- [ ] Tables match required schema: `datasets`, `rows`, `fts_rows` (FTS5), `snapshots`, `snapshot_rows`, `views`.
- [ ] Row JSON stored in compressed form (zlib or lz4), deterministic.
- [ ] `row_hash = sha256(canonical_json(row))`.
- [ ] `fingerprint = sha256(concat(sorted(row_hashes)))` or equivalent deterministic method.
- [ ] Bounded transactions per ingest (chunking).

## Security

- [ ] No shell execution capability anywhere in the codebase.
- [ ] No arbitrary filesystem reads.
- [ ] No web/network fetch as a core feature.
- [ ] DSL nesting depth and allowed ops validated; unknown fields handled by documented policy.
- [ ] FTS queries sanitized/escaped to prevent injection.
- [ ] `max_rows` and `max_cells` safety caps enforced.

## Observability

- [ ] Each tool call logged as JSONL with fields: `ts`, `request_id`, `tool`, `action`, `dataset_id`, `ok`, `chars_out`, `rows_out`, `ms`.
- [ ] No sensitive data content in logs.

## Repo Structure & Documentation

- [ ] Repo layout matches CLAUDE.md section 9 (`src/<pkg>/`, `docs/`, `examples/`, `tests/`).
- [ ] `docs/spec.md` — tool schemas with request/response examples.
- [ ] `docs/dsl.md` — where/select DSL grammar and validation rules.
- [ ] `docs/storage.md` — SQLite schema, WAL, hashing strategy.
- [ ] `docs/diff-format.md` — TSV diff columns and semantics.
- [ ] `docs/test-plan.md` — unit/integration test plan and fixtures.
- [ ] `examples/sample.jsonl` — sample data file.
- [ ] `examples/demo_calls.md` — end-to-end flow: ingest -> view paging -> snapshot diff -> export.
- [ ] `README.md` — quickstart, tool overview, budgets, cursor paging, diff format, safety boundaries.

## Deployment

- [ ] Server listens on `127.0.0.1:8000` and exposes `/mcp`.
- [ ] Env vars: `CS_DB_PATH`, `CS_HMAC_KEY` / `CS_HMAC_KEY_FILE`, `CS_LOG_PATH`.
- [ ] `docs/deploy.md` with systemd unit example, SQLite WAL/backup notes, `claude mcp add` command.
- [ ] `pip install -e .` and `pytest -q` work from a clean venv.

## Final Gate

- [ ] `pytest -q` passes with zero failures.
- [ ] All items above are checked.
