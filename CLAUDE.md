
# CLAUDE.md — Context Shaper MCP (Token-Native View Layer)
This is the single source of truth for planning + design + build + test + review + document + deploy.  
Follow the prompts in order. Do not deviate from constraints.

---

## 0) One-sentence product
Build an MCP server that **turns any pasted/ingested data** (JSON/JSONL/CSV/TSV/text) into **token/char-budgeted, cursor-paginated, TSV-compiled views**, with **snapshot + diff** (delta-first) and **export**, using **few “fat tools”** (not API wrappers).

---

## 1) Why this exists (core idea)
Most MCP servers are “API wrappers” that return **large JSON** and hope the model handles it. That fails in agent workflows because record sizes vary wildly and JSON is token-inefficient.

This server is MCP-native by exploiting:
- **Server-controlled cursor pagination** where “page size” is defined as a **char/token budget**, not row count.
- **Stateful objects** (dataset/view/snapshot) so agents can request *small, composable slices* and *diffs* instead of re-ingesting full blobs.

### Differentiators (must remain true)
1) **Hard budget guarantee**: every content output is bounded by `budget.max_chars` (with `reserve_chars`).
2) **Default TSV compiler**: JSON only for small metadata; content is TSV/CSV/YAML/Markdown.
3) **Delta-first**: snapshots + diffs are first-class; diff output is also budget-paged.
4) **Few tools, wide coverage**: exactly 4 tools (datasets/view/snapshots/export) covering the workflow.

---

## 2) Constraints (non-negotiable)
### Security & capability boundaries
- **NO** shell execution
- **NO** reading arbitrary files
- **NO** web/network fetching as a core feature (v0 is offline; only ingests raw payload passed to tools)
- Inputs must be size-limited (`max_bytes` default 5MB) to prevent DoS.

### Tool design
- Exactly **4 tools**: `datasets`, `view`, `snapshots`, `export`.
- All tools return an envelope: `{"ok": true, "data": ...}` or `{"ok": false, "error": ...}`
- No uncaught exceptions to user.

### Runtime
- Must run on **2c4g** VPS.
- Use **SQLite** (WAL) as storage; keep dependencies minimal.

---

## 3) Definition of Done (DoD)
All of the following must be true:
1) `view` and `snapshots.diff` never exceed `budget.max_chars` (unit tests prove it).
2) Cursor pagination is deterministic and continuous (tests: concatenating pages reproduces full result set).
3) Cursor is **HMAC-signed**; forged/modified cursors fail safely.
4) `datasets.ingest` supports: `jsonl`, `json`, `csv`, `tsv`, `text` with `max_bytes` enforcement.
5) `snapshots.create` + `snapshots.diff` produce correct `ADD|DEL|MOD` with `changed_fields`.
6) Default output is **TSV**; JSON is used only for small metadata.
7) `pytest -q` passes; repo includes docs/spec + examples + deploy notes.

---

## 4) Tool API Specification (must implement exactly)

### 4.1 Envelope (all tools)
Success:
```json
{"ok": true, "data": {...}}
````

Failure:

```json
{"ok": false, "error": {"code": "BAD_REQUEST|TOO_LARGE|BAD_CURSOR|BAD_DSL|NOT_FOUND|INTERNAL", "message": "...", "details": {...}}}
```

Hard rule: error messages must be short and budget-safe.

### 4.2 Budget object (for any content output)

```json
"budget": {
  "max_chars": 12000,
  "max_rows": 200,
  "max_cells": 4000,
  "reserve_chars": 800
}
```

Semantics:

* Output content length **MUST** satisfy: `len(content) <= max_chars`
* `reserve_chars` is reserved for wrapper metadata and must be accounted for.
* `max_rows/max_cells` are safety caps for wide/long outputs.

### 4.3 Tool: `datasets`

Single tool for ingest + management.

Request:

```json
{
  "action": "ingest|list|get|stats|delete",
  "dataset_id": "ds_... (required for get/stats/delete)",
  "input": {
    "type": "jsonl|json|csv|tsv|text",
    "data": "string payload",
    "content_encoding": "identity|gzip|base64"
  },
  "meta": {"title": "...", "source": "...", "tags": ["..."]},
  "options": {
    "max_bytes": 5242880,
    "primary_key": "id (optional)",
    "infer_schema": true,
    "normalize_keys": true,
    "fts_fields": ["title","body"]  // optional, defaults empty
  }
}
```

Response (ingest):

```json
{
  "ok": true,
  "data": {
    "dataset_id": "ds_...",
    "row_count": 1234,
    "schema": [{"name":"id","type":"string"}, ...],
    "warnings": ["..."],
    "next_suggested_call": {"tool":"view","args":{"dataset_id":"ds_...","select":["id"],"budget":{"max_chars":8000}}}
  }
}
```

### 4.4 Tool: `view` (core)

Produces a **budget-bounded** compiled view with **cursor pagination**.

Request:

```json
{
  "dataset_id": "ds_...",
  "select": ["id","title","updated_at","body:truncate(200)"],
  "where": {"and":[{"field":"title","op":"~","value":"MCP"}]},
  "order": [{"field":"updated_at","dir":"desc"}],
  "format": {"type":"tsv","header": true},
  "budget": {"max_chars": 12000, "max_rows": 100, "reserve_chars": 800},
  "cursor": null
}
```

Response:

```json
{
  "ok": true,
  "data": {
    "content_type": "text/tab-separated-values",
    "content": "...\n",
    "row_count_returned": 57,
    "estimated_chars": 11340,
    "view_id": "vw_...",
    "next_cursor": "c_... or null",
    "next_suggested_call": {"tool":"view","args":{"dataset_id":"ds_...","cursor":"c_..."}}
  }
}
```

**Hard rules**:

* If `cursor` is provided, ignore `select/where/order/format/budget` fields except as validation (cursor carries the canonical query).
* Cursor is **opaque** and **HMAC-signed**.
* Server chooses page size by fitting rows into `max_chars - reserve_chars`.

### 4.5 Tool: `snapshots`

Request:

```json
{
  "action": "create|diff|get|list|delete",
  "dataset_id": "ds_... (for create/list)",
  "snapshot_id": "sn_... (for get/delete)",
  "a": "sn_... (for diff)",
  "b": "sn_... (for diff)",
  "mode": "row",
  "select": ["id","title","updated_at"],
  "format": {"type":"tsv","header": true},
  "budget": {"max_chars": 14000, "max_rows": 200, "reserve_chars": 800},
  "cursor": null
}
```

Diff output format (TSV) fixed leading columns:

* `op` ∈ `ADD|DEL|MOD`
* `id` (or primary key)
* `changed_fields` (comma-separated field names; empty for ADD/DEL)
* then projected columns

Example:

```
op	id	changed_fields	title	updated_at
MOD	123	title	"new title"	2026-02-01
ADD	999		"..."	2026-02-10
DEL	456
```

Diff response is cursor-paginated with budget guarantee.

### 4.6 Tool: `export`

Request:

```json
{
  "source": {"type":"dataset|view|diff|snapshot", "id":"..."},
  "format": {"type":"tsv|yaml|markdown", "style":"report_table|plain"},
  "budget": {"max_chars": 16000, "reserve_chars": 800},
  "cursor": null
}
```

Response:

```json
{"ok": true, "data": {"content_type":"text/markdown", "content":"...", "next_cursor": null}}
```

All exports are budget-bounded and cursor-paginated if needed.

---

## 5) DSL Specification (safe, structured; no SQL string building)

### 5.1 `where` AST

* Supports: `and`, `or`, leaf predicates
* Predicate:

  * `field`: string
  * `op`: one of `== != > >= < <= in ~ prefix`
  * `value`: JSON primitive or array (for `in`)
* `~` uses FTS5 match (escaped/sanitized)
* Maximum nesting depth: default 8 (configurable)

### 5.2 `select` expressions

Accept strings:

* `field`
* `alias:field`
* `field:truncate(n)`
* `field:lower() | upper() | len()`
* `field:join(sep)` for arrays
  Truncation is deterministic; truncate must happen *before* TSV emission.

---

## 6) Storage (SQLite) — minimal schema

Required tables (names may vary, semantics must match):

* `datasets(dataset_id TEXT PK, created_at TEXT, meta_json TEXT, schema_json TEXT, primary_key TEXT)`
* `rows(dataset_id TEXT, row_id TEXT, row_json BLOB, row_hash TEXT, updated_at TEXT, PRIMARY KEY(dataset_id,row_id))`
* `fts_rows(dataset_id TEXT, row_id TEXT, text TEXT)` with FTS5 (optional)
* `snapshots(snapshot_id TEXT PK, dataset_id TEXT, created_at TEXT, fingerprint TEXT)`
* `snapshot_rows(snapshot_id TEXT, row_id TEXT, row_hash TEXT, PRIMARY KEY(snapshot_id,row_id))`
* `views(view_id TEXT PK, dataset_id TEXT, query_json TEXT, query_hash TEXT, created_at TEXT)`

DB settings:

* WAL mode
* busy_timeout set
* bounded transactions per ingest (chunking)

Row storage:

* Store row JSON in compressed form (zlib or lz4); choose one and keep deterministic.

Hashing:

* `row_hash = sha256(canonical_json(row))`
* `fingerprint = sha256(concat(sorted(row_hashes)))` or similar deterministic method

---

## 7) Cursor design (must be HMAC-signed)

Cursor payload (JSON) includes:

* `dataset_id`, `query_hash`, `offset`, `format`, `budget_profile_id`, `view_id`, and any other canonical query fields
  Encode:
* `base64url(payload_json) + "." + base64url(hmac_sha256(payload_json, secret))`
  Decode:
* Verify signature; reject on mismatch.
  Secret:
* Load from `CS_HMAC_KEY` env or `CS_HMAC_KEY_FILE`.

---

## 8) Observability (minimal, required)

Log each tool call as JSONL:

* `ts`, `request_id`, `tool`, `action`, `dataset_id`, `ok`, `chars_out`, `rows_out`, `ms`
  No sensitive data content in logs.

---

## 9) Repo layout (required)

```
src/<pkg>/
  server.py
  schemas.py
  storage.py
  budget.py
  cursor.py
  dsl.py
  tools/
    datasets.py
    view.py
    snapshots.py
    export.py
docs/
  spec.md
  dsl.md
  storage.md
  diff-format.md
  test-plan.md
examples/
  sample.jsonl
  demo_calls.md
tests/
  fixtures/
  test_budget.py
  test_cursor.py
  test_ingest.py
  test_view.py
  test_snapshots.py
  test_export.py
README.md
```

---

## 10) AI-Native Development Loop (Plan → Design → Build → Test → Review → Document → Deploy)

You will execute the following prompts in order. **Each prompt is self-contained** and restates constraints.
Run `pytest -q` after each build step.

---

# PROMPT 1 — PLAN (NO CODE)

**Paste into Claude Code:**

```text
You are implementing an MCP server named "Context Shaper MCP" (Token-Native View Layer).
Core idea: turn arbitrary ingested data (json/jsonl/csv/tsv/text) into token/char-budgeted, cursor-paginated TSV views, with snapshot+diff and export.
Non-negotiable constraints:
- Exactly 4 tools: datasets, view, snapshots, export.
- No shell execution, no arbitrary file reads, no web/network fetch core feature.
- Default output TSV; JSON only for small metadata.
- All content outputs strictly bounded by budget.max_chars (reserve_chars applied).
- Cursor is opaque and HMAC-signed; server controls page size by char budget.
Task: produce ONLY planning artifacts (no code):
1) A 1-page Project Charter in docs/charter.md including success metrics + non-goals + threat model.
2) A checklist for Definition of Done in docs/done.md.
Make sure these align with CLAUDE.md.
```

---

# PROMPT 2 — DESIGN (NO BUSINESS CODE)

**Paste into Claude Code:**

```text
Design phase for Context Shaper MCP.
Constraints (repeat): 4 tools only; TSV default; strict budget; HMAC cursor; SQLite storage; no shell/fs/web.
Task: create docs/ specs (no business logic implementation):
- docs/spec.md: tool schemas (datasets/view/snapshots/export) with request/response examples
- docs/dsl.md: where/select DSL grammar + validation rules
- docs/storage.md: sqlite schema + WAL + hashing strategy
- docs/diff-format.md: TSV diff columns and semantics
- docs/test-plan.md: unit/integration tests and fixtures
Do not implement tool logic yet. Keep specs consistent with CLAUDE.md.
```

---

# PROMPT 3 — BUILD 1 (SKELETON + VIEW ONLY)

**Paste into Claude Code:**

```text
Build phase 1 for Context Shaper MCP.
Constraints: 4 tools total; TSV default; strict budget; HMAC cursor; SQLite; no shell/fs/web.
Implement repository skeleton + the full view tool (budgeted TSV pagination + cursor).
- Create pyproject.toml, README stub, and src package layout.
- Implement: server.py (FastMCP http), schemas.py (envelope), budget.py (TSV compiler + paginator), cursor.py (HMAC encode/decode), dsl.py (validator stubs OK), storage.py (sqlite init minimal).
- Implement tool: view (must work end-to-end on a small in-memory or sqlite-backed dataset; you may stub datasets ingestion for now with a seeded dataset for tests).
Testing required (pytest):
- test_budget: len(content) <= max_chars always
- test_cursor: forged cursor fails; valid cursor continues
- test_view: paging through cursor yields concatenation equal to full TSV result
Do NOT implement datasets/snapshots/export business logic beyond stubs.
```

---

# PROMPT 4 — BUILD 2 (DATASETS INGEST)

**Paste into Claude Code:**

```text
Build phase 2: implement datasets tool fully.
Constraints: 4 tools only; no shell/fs/web; strict max_bytes; TSV default for view; envelope errors.
Implement datasets actions: ingest/list/get/stats/delete.
Ingest supports: jsonl, json, csv, tsv, text with content_encoding identity|gzip|base64 and max_bytes default 5MB.
- Infer schema types (string/number/bool/null) deterministically.
- primary_key: if provided use that field; else auto-generate row_id.
- Optional FTS5: if options.fts_fields non-empty, build fts_rows with concatenated text.
Update view to query sqlite rows; implement where op "~" against FTS (sanitized).
Add tests:
- ingest each format, row_count/schema correct
- enforce max_bytes
- view with where(~) filters expected rows
```

---

# PROMPT 5 — BUILD 3 (SNAPSHOTS + DIFF)

**Paste into Claude Code:**

```text
Build phase 3: implement snapshots tool: create/list/get/delete and diff with ADD|DEL|MOD.
Constraints: strict budget for diff output with cursor pagination; TSV default; envelope errors; HMAC cursor.
Implement:
- snapshots.create: compute fingerprint; store snapshot_rows(row_id,row_hash)
- snapshots.diff: compare snapshot_rows; produce TSV rows with fixed columns op,id,changed_fields then projected select fields
- MOD must compute changed_fields by comparing decompressed row_json fields (deterministic ordering)
- diff output must be budget-paged with cursor like view
Add tests:
- create snapshot on dataset A, mutate dataset to B (or ingest B as new dataset) then diff results match expected ADD/DEL/MOD
- diff respects budget max_chars and paginates via cursor
```

---

# PROMPT 6 — BUILD 4 (EXPORT)

**Paste into Claude Code:**

```text
Build phase 4: implement export tool.
Constraints: budget-bounded output; cursor pagination supported; default TSV; envelope errors.
Export sources: dataset/view/diff/snapshot. Formats: tsv/yaml/markdown.
- markdown style "report_table" should output a compact table + metadata (row counts) and remain budget-bounded.
- If output exceeds budget, provide next_cursor and continue.
Add tests:
- export markdown content_type correct; budget enforced
- multi-page export via cursor consistent
```

---

# PROMPT 7 — REVIEW/HARDEN (SECURITY + RELIABILITY)

**Paste into Claude Code:**

```text
Perform a security + reliability review and apply fixes.
Constraints: no new tools; keep 4 tools; no shell/fs/web.
Tasks:
- Ensure all outputs pass through budget gate (including errors and markdown).
- Validate DSL nesting depth and allowed ops; reject unknown fields by policy (warn vs error must be documented).
- Ensure FTS queries are sanitized/escaped.
- Ensure cursor payload cannot be tampered; dataset_id and query_hash must be enforced.
- Add rate-limits / max_rows caps (configurable) to prevent abuse.
- Improve error codes and add request_id logging.
Output:
1) docs/review.md listing issues found and fixes made.
2) Updated tests covering at least one previously vulnerable path.
```

---

# PROMPT 8 — DOCUMENT (README + EXAMPLES)

**Paste into Claude Code:**

```text
Documentation pass.
Constraints: emphasize differentiators: token/char-budget pagination, TSV compiler, delta-first snapshots.
Tasks:
- Write a complete README.md with: quickstart, tool overview, budgets, cursor paging, diff format, safety boundaries.
- Add examples/sample.jsonl and examples/demo_calls.md showing ingest -> view paging -> snapshot diff -> export.
- Ensure commands are copy-pastable (venv install, pytest, run server).
Do not add new features.
```

---

# PROMPT 9 — DEPLOY (LOCAL + VPS)

**Paste into Claude Code:**

```text
Deployment packaging.
Constraints: server listens on 127.0.0.1:8000 by default; no auth built-in required for v0; suggest reverse proxy for external.
Tasks:
- Add docs/deploy.md with:
  - environment variables: CS_DB_PATH, CS_HMAC_KEY or CS_HMAC_KEY_FILE, CS_LOG_PATH
  - systemd unit example
  - sqlite WAL notes and backup notes
  - claude mcp add command for http transport
- Ensure server.py reads env vars and creates DB path if needed (safe).
No new runtime dependencies beyond minimal.
```

---

## 11) Runtime commands (must work)

### Install & test

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e .
pytest -q
```

### Run server (HTTP)

```bash
export CS_DB_PATH=./data/db.sqlite
export CS_HMAC_KEY="change-me"
python -m <pkg>.server
# should listen on 127.0.0.1:8000 and expose /mcp
```

### Connect from Claude Code (project scope)

```bash
claude mcp add --transport http --scope project context-shaper http://127.0.0.1:8000/mcp
```

---

## 12) Implementation notes (do not skip)

* Default format: TSV with header.
* Default budget: max_chars=12000 reserve_chars=800.
* Every tool must include `next_suggested_call` when appropriate.
* Never return full raw payload; always compiled slices.
* Keep tools “fat”; do not add new tools.

---

## 13) If something conflicts

This file (`CLAUDE.md`) overrides any ad-hoc instruction.
If a prompt asks for something outside constraints (shell, FS, web), refuse and explain in docs/review.md.
