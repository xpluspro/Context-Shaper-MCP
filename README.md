# Context Shaper MCP

An MCP server that turns any pasted or ingested data (JSON, JSONL, CSV, TSV, plain text) into **token/char-budgeted, cursor-paginated, TSV-compiled views** with **snapshot + diff** and **multi-format export**.

Built for agent workflows where record sizes vary wildly and JSON is token-inefficient.

---

## Why This Exists

Most MCP servers are thin API wrappers that return large JSON blobs and hope the model handles it. That fails in agent loops because:

- A single API response can consume an entire context window.
- JSON is 2-3x more tokens than the same data in TSV.
- There is no way to request "just the changes" between two states.

Context Shaper solves this with three design principles:

1. **Hard budget guarantee** -- every content output is bounded by `budget.max_chars`. The server decides how many rows fit, not the caller.
2. **TSV-first** -- content is compiled to TSV (or YAML/Markdown). JSON is only used for small metadata envelopes.
3. **Delta-first** -- snapshots and diffs are first-class. An agent can ask "what changed?" instead of re-reading the full dataset.

---

## Quickstart

```bash
# Clone and enter the project
cd week3

# Create virtualenv and install
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"

# Run tests
pytest -q

# Start the server
export CS_DB_PATH=./data/db.sqlite
export CS_HMAC_KEY="change-me"
python -m context_shaper.server
# Listening on 127.0.0.1:8000, endpoint /mcp
```

### Connect from Claude Code

```bash
claude mcp add --transport http --scope project context-shaper http://127.0.0.1:8000/mcp
```

---

## Tool Overview

Context Shaper exposes exactly **4 tools**. Every tool returns a standard envelope:

```
Success: {"ok": true, "data": {...}}
Failure: {"ok": false, "error": {"code": "...", "message": "..."}}
```

### 1. `datasets` -- ingest and manage data

| Action | Description |
|--------|-------------|
| `ingest` | Parse a string payload (jsonl/json/csv/tsv/text) and store it. Supports `gzip` and `base64` encoding. Enforces `max_bytes` (default 5 MB). |
| `list` | List all datasets with row counts. |
| `get` | Get full metadata for one dataset. |
| `stats` | Schema, snapshot count, FTS status, storage bytes. |
| `delete` | Delete a dataset and cascade (rows, snapshots, views). |

### 2. `view` -- budget-bounded TSV with cursor pagination

The core tool. Produces a TSV slice of a dataset that fits within a char budget.

```
view(dataset_id, select, where, order, budget)
  -> TSV content + next_cursor (if more pages)
```

Features:
- **Column projection**: `select: ["id", "title", "body:truncate(200)"]`
- **Filtering**: structured `where` AST with operators `== != > >= < <= in ~ prefix`
- **Full-text search**: `~` operator queries the FTS5 index (sanitized)
- **Sorting**: `order: [{"field": "score", "dir": "desc"}]`
- **Cursor pagination**: opaque, HMAC-signed; the server controls page size

### 3. `snapshots` -- point-in-time capture and diff

| Action | Description |
|--------|-------------|
| `create` | Freeze current dataset state. Stores row hashes + compressed row data. Computes a deterministic fingerprint. |
| `diff` | Compare two snapshots. Produces `ADD\|DEL\|MOD` rows with `changed_fields`. Budget-paged with cursor. |
| `list` | List snapshots for a dataset. |
| `get` | Get snapshot metadata (row count, fingerprint). |
| `delete` | Delete a snapshot. |

### 4. `export` -- multi-format output

Re-format data from any source (dataset, view, snapshot, diff) into:

| Format | Content-Type | Notes |
|--------|-------------|-------|
| `tsv` | `text/tab-separated-values` | Default. Header + data rows. |
| `yaml` | `text/yaml` | List of records. |
| `markdown` | `text/markdown` | Pipe table. `report_table` style adds heading + row count footer. |

All exports are budget-bounded and cursor-paginated.

---

## Budget System

Every tool that produces content accepts a `budget` object:

```json
{
  "max_chars": 12000,
  "max_rows": 200,
  "max_cells": 4000,
  "reserve_chars": 800
}
```

**Rules:**

- Content length is guaranteed to satisfy: `len(content) <= max_chars - reserve_chars`
- `reserve_chars` leaves room for the JSON envelope wrapping the content.
- `max_rows` and `max_cells` are independent safety caps.
- If the full result doesn't fit, the server returns a `next_cursor` to continue.

Defaults: `max_chars=12000`, `reserve_chars=800`, `max_rows=200`, `max_cells=4000`.

The export tool uses slightly larger defaults: `max_chars=16000`, `reserve_chars=800`.

---

## Cursor Pagination

Cursors are opaque strings structured as:

```
base64url(payload_json) + "." + base64url(hmac_sha256(payload_json, secret))
```

**Properties:**

- The cursor carries the full canonical query (dataset_id, select, where, order, format, budget, offset). When a cursor is provided, all other parameters are ignored.
- Cursors are HMAC-signed. Tampered or forged cursors are rejected with `BAD_CURSOR`.
- The server controls page size by fitting as many rows as possible into `max_chars - reserve_chars`.
- Concatenating all pages reproduces the full result set (proven by integration tests).

**Pagination flow:**

1. Make the initial call with your query and budget.
2. If `next_cursor` is non-null, there are more pages.
3. Follow `next_suggested_call` to get the next page.
4. Repeat until `next_cursor` is `null`.

---

## Diff Format

The `snapshots.diff` action compares snapshot `a` (baseline) against `b` (current) and produces TSV with fixed leading columns:

```
op      id      changed_fields      title       score
MOD     1       title               New Title   10
ADD     3                           Added Row   30
DEL     2                           Deleted     20
```

| Column | Description |
|--------|-------------|
| `op` | `ADD` (in b, not a), `DEL` (in a, not b), `MOD` (both, hash differs) |
| `id` | Primary key value |
| `changed_fields` | Comma-separated field names that changed (MOD only; empty for ADD/DEL) |
| *projected* | Remaining columns from `select` (or all schema fields) |

**Row ordering:** MOD first (sorted by id), then ADD (sorted by id), then DEL (sorted by id).

`changed_fields` is computed by decompressing both row versions, comparing field-by-field with JSON equality, and returning alphabetically sorted field names.

Diff output is budget-paged with HMAC cursor, identical to `view` pagination.

---

## Safety Boundaries

| Boundary | Enforcement |
|----------|-------------|
| No shell execution | Not implemented; no capability exists |
| No filesystem reads | Data enters only via `datasets.ingest` payload |
| No network fetch | v0 is fully offline |
| Payload size | `max_bytes` default 5 MB on ingest (raw and decoded) |
| Row count | `max_rows` default 100,000 on ingest |
| Budget guarantee | Every content output passes through a budget gate |
| Cursor integrity | HMAC-SHA256 signed; constant-time comparison |
| FTS injection | Query values sanitized (operators, keywords, column filters stripped) |
| DSL depth | `where` AST limited to 8 levels of nesting |
| Error messages | Truncated to 200 chars to prevent information leakage |
| Cursor size | Max 64 KB to prevent abuse |

---

## DSL Reference

### `where` clause

Structured AST -- no SQL string building.

```json
{
  "and": [
    {"field": "score", "op": ">=", "value": 10},
    {"field": "title", "op": "~",  "value": "MCP"}
  ]
}
```

Supported operators: `==`, `!=`, `>`, `>=`, `<`, `<=`, `in`, `~` (FTS), `prefix`.

Compound: `and`, `or` (max nesting depth: 8).

### `select` expressions

| Expression | Effect |
|------------|--------|
| `"title"` | Select field as-is |
| `"name:title"` | Alias `title` as `name` |
| `"body:truncate(200)"` | Truncate to 200 chars |
| `"title:lower()"` | Lowercase |
| `"title:upper()"` | Uppercase |
| `"title:len()"` | Character count |
| `"tags:join(, )"` | Join array with separator |

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `CS_DB_PATH` | `./data/db.sqlite` | SQLite database path |
| `CS_HMAC_KEY` | `default-dev-key-change-me` | HMAC secret for cursor signing |
| `CS_HMAC_KEY_FILE` | *(none)* | Path to file containing HMAC secret |
| `CS_LOG_PATH` | *(none)* | Path for JSONL access log |

---

## Project Structure

```
src/context_shaper/
  server.py         FastMCP HTTP server + JSONL logging
  schemas.py        Envelope helpers, Budget dataclass, error codes
  storage.py        SQLite layer (WAL, zlib compression, FTS5)
  budget.py         TSV compiler + budget paginator
  cursor.py         HMAC-signed cursor encode/decode
  dsl.py            Where/select/order validation + FTS sanitization
  tools/
    datasets.py     Ingest (5 formats), list, get, stats, delete
    view.py         Budget-bounded TSV views with cursor pagination
    snapshots.py    Create, diff (ADD|DEL|MOD), list, get, delete
    export.py       Multi-format export (TSV, YAML, Markdown)
docs/
  spec.md           Full tool API schemas with examples
  dsl.md            DSL grammar and validation rules
  storage.md        SQLite schema, WAL, hashing strategy
  diff-format.md    Diff column layout and semantics
  test-plan.md      Test strategy and fixture design
  charter.md        Project charter, success metrics, threat model
  done.md           Definition of Done checklist
  review.md         Security review findings and fixes
examples/
  sample.jsonl      Sample dataset for testing
  demo_calls.md     Walkthrough: ingest -> view -> snapshot -> diff -> export
tests/
  test_budget.py    Budget enforcement tests
  test_cursor.py    HMAC cursor encode/decode/tamper tests
  test_ingest.py    Ingest format + size limit tests
  test_view.py      View pagination + DSL filtering tests
  test_snapshots.py Snapshot CRUD + diff tests
  test_export.py    Export format + budget + pagination tests
  test_security.py  Security regression tests
```

---

## License

Internal project -- no license specified.
