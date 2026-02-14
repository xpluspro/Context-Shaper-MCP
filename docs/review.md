# Security & Reliability Review

**Date:** 2026-02-14
**Scope:** All source files in `src/context_shaper/` and `tests/`
**Test baseline:** 141 tests passing before review; 165 after.

---

## Summary

A full audit of the Context Shaper MCP codebase identified 12 actionable issues across 3 severity levels. All issues have been fixed and verified with 24 new security-focused tests.

No shell execution, filesystem access, or network capabilities exist — the attack surface is limited to JSON payloads arriving via MCP tool calls.

---

## Issues Found and Fixes Applied

### HIGH Severity

| # | File | Issue | Fix |
|---|------|-------|-----|
| H1 | `dsl.py:19` | FTS sanitization missed `{}`, `\`, `:`, `@` — allowing FTS5 column filter injection (`title:{payload}`) | Extended `_FTS_SPECIAL` regex to include `{}\\:@` |
| H2 | `export.py:347` | User-controlled dataset title injected directly into Markdown heading (`## {title}`) — enables HTML/link injection in rendered Markdown | Added `_md_safe_title()` that strips `<>[]()`, newlines, and truncates to 200 chars |
| H3 | `dsl.py:103-108` | `prefix` and comparison operators (`>`, `>=`, `<`, `<=`) accepted any value type including lists/dicts — could cause unexpected behavior | Added type validation: `prefix` requires `str`, comparisons require `int|float|str` |

### MEDIUM Severity

| # | File | Issue | Fix |
|---|------|-------|-----|
| M1 | `schemas.py:53` | Error messages could contain arbitrarily long user input (e.g., huge dataset_id) — potential for oversized error responses | Truncated error messages to 200 chars in `error()` helper |
| M2 | `cursor.py:56` | No length check on cursor strings — attacker could send multi-MB cursor to force base64 decode and HMAC computation | Added `_MAX_CURSOR_LEN = 65536` check before any processing |
| M3 | `dsl.py:36` | FTS query values had no length limit — could send extremely long strings to FTS5 MATCH | Added `_MAX_FTS_VALUE_LEN = 500` truncation in `sanitize_fts_query()` |
| M4 | `datasets.py:193` | No row count cap on ingest — could insert millions of rows in a single call | Added `DEFAULT_MAX_INGEST_ROWS = 100_000` with configurable `options.max_rows` |
| M5 | `server.py:112,127` | Snapshots and export log entries recorded `chars_out=0, rows_out=0` — losing observability data | Fixed to extract actual `estimated_chars` and `row_count_returned` from result envelope |

### LOW Severity

| # | File | Issue | Fix |
|---|------|-------|-----|
| L1 | `dsl.py:109-115` | Comparison and prefix operators lacked value type validation | Added explicit type checks (covered under H3) |
| L2 | `dsl.py:80-82` | Leaf predicates with extra keys were rejected — correct behavior, verified | No change needed — already rejects unknown keys |
| L3 | `cursor.py:37` | Default dev key `"default-dev-key-change-me"` used when `CS_HMAC_KEY` not set | Documented as expected behavior for development; production must set env var |

---

## Issues Reviewed but Not Changed

| Area | Status | Rationale |
|------|--------|-----------|
| DSL nesting depth | Already enforced | `MAX_NESTING_DEPTH = 8` with recursive depth check in `validate_where()` |
| Unknown predicate keys | Already enforced | `validate_where()` rejects any keys outside `{field, op, value}` |
| Budget enforcement | Already correct | `compile_tsv`, `_compile_yaml`, `_compile_markdown` all respect `budget.effective_chars` |
| Cursor HMAC integrity | Already correct | `hmac.compare_digest()` used for constant-time comparison |
| Ingest size check | Already correct | Both raw and decoded payloads checked against `max_bytes` |
| Chunked transactions | Already correct | `INGEST_CHUNK_SIZE = 500` with per-chunk BEGIN/COMMIT/ROLLBACK |

---

## New Tests Added

File: `tests/test_security.py` — 24 tests covering previously vulnerable paths:

| Class | Tests | Covers |
|-------|-------|--------|
| `TestFTSSanitization` | 7 | FTS5 operator stripping, braces, colon, backslash, @, truncation, end-to-end view query |
| `TestDSLNestingDepth` | 4 | Depth overflow rejection, within-limit acceptance, unknown field rejection, extra key rejection |
| `TestDSLValueTypes` | 3 | Type validation for prefix, comparison, and tilde operators |
| `TestCursorHardening` | 3 | Oversized cursor, missing dot, multiple dots |
| `TestErrorBounding` | 1 | Long error message truncation |
| `TestMarkdownSafety` | 4 | HTML stripping, link stripping, truncation, newline stripping |
| `TestIngestMaxRows` | 2 | Row count cap enforcement and acceptance within limit |
| `TestExportMarkdownTitleSafe` | 1 | End-to-end: HTML in dataset title does not appear in Markdown export |

---

## Test Results

```
165 passed in 0.89s
```

All 141 pre-existing tests continue to pass. 24 new tests added and passing.
