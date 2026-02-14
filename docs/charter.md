# Project Charter — Context Shaper MCP

## Product

An MCP server that turns any ingested data (JSON/JSONL/CSV/TSV/text) into token/char-budgeted, cursor-paginated TSV views, with snapshot+diff and export, using few "fat tools" instead of API wrappers.

## Problem

Most MCP servers are API wrappers that return large JSON blobs and hope the model handles them. This fails in agent workflows because record sizes vary wildly and JSON is token-inefficient. Agents need bounded, composable slices — not full payloads.

## Differentiators

1. **Hard budget guarantee** — every content output is bounded by `budget.max_chars` with `reserve_chars` accounted for.
2. **Default TSV compiler** — JSON only for small metadata; content is TSV (or CSV/YAML/Markdown on export).
3. **Delta-first** — snapshots and diffs are first-class; diff output is also budget-paged.
4. **Few tools, wide coverage** — exactly 4 tools (`datasets`, `view`, `snapshots`, `export`) cover the full workflow.

## Success Metrics

| # | Metric | Verification |
|---|--------|--------------|
| 1 | `view` and `snapshots.diff` never exceed `budget.max_chars` | Unit tests prove it for edge cases (empty, single-row, exactly-at-limit, over-limit rows) |
| 2 | Cursor pagination is deterministic and continuous | Integration test: concatenating all pages reproduces the full result set |
| 3 | HMAC-signed cursors reject forged/modified payloads | Unit test: tampered cursor returns `BAD_CURSOR` error |
| 4 | `datasets.ingest` accepts jsonl, json, csv, tsv, text with `max_bytes` enforcement | Unit tests per format; oversized payload returns `TOO_LARGE` |
| 5 | `snapshots.diff` produces correct `ADD\|DEL\|MOD` with `changed_fields` | Integration test: ingest A, snapshot, mutate to B, snapshot, diff matches expected |
| 6 | Default output is TSV; JSON only for metadata envelopes | Code review + test assertions on `content_type` |
| 7 | `pytest -q` passes; repo includes docs, examples, deploy notes | CI gate |

## Non-Goals

- **No shell execution** — the server never spawns processes.
- **No arbitrary file reads** — data enters only via the `datasets.ingest` tool payload.
- **No web/network fetch** — v0 is offline; no HTTP client calls.
- **No built-in authentication** — v0 relies on reverse proxy for external access.
- **No additional tools** — the tool count stays at exactly 4; no thin wrappers.
- **No streaming transport** — v0 uses HTTP with JSON envelopes; no SSE/WebSocket.
- **No SQL string building** — all queries use a structured DSL AST, never raw SQL from user input.

## Threat Model

| Threat | Attack Vector | Mitigation |
|--------|--------------|------------|
| **Oversized payload** | Attacker sends >5 MB ingest payload to exhaust memory | `max_bytes` cap (default 5 MB); reject with `TOO_LARGE` before parsing |
| **Budget overflow** | Crafted query returns content exceeding context window | Every content output passes through budget gate; `reserve_chars` reserved for envelope metadata |
| **Cursor forgery** | Client modifies cursor to access other datasets or skip auth | HMAC-SHA256 signature on cursor payload; mismatch returns `BAD_CURSOR`; cursor carries canonical `dataset_id` + `query_hash` |
| **DSL injection** | Malicious `where` clause attempts SQL injection or unbounded recursion | Structured AST with allowed-ops whitelist (`== != > >= < <= in ~ prefix`); max nesting depth (default 8); FTS queries sanitized/escaped |
| **DoS via wide/long output** | Request with no filters on large dataset | `max_rows` and `max_cells` safety caps; budget truncation; chunked ingest transactions |
| **Information leakage** | Error messages expose internal state or data | Error messages are short and budget-safe; no sensitive content in JSONL logs; never return raw payload |
| **Storage exhaustion** | Repeated large ingests fill disk | Bounded ingest size; SQLite WAL mode on constrained VPS (2c4g); datasets can be deleted |

## Runtime Constraints

- Must run on a **2c4g** VPS.
- **SQLite** (WAL mode) as sole storage backend; minimal dependencies.
- Server listens on `127.0.0.1:8000` exposing `/mcp`.
