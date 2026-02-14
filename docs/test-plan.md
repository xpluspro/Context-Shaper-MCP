# Test Plan

All tests use `pytest`. This document defines the test modules, what each covers, and the fixtures needed.

---

## Test Modules

Matching the required repo layout in `tests/`:

| Module | Covers | Type |
|--------|--------|------|
| `test_budget.py` | Budget enforcement, TSV compilation | Unit |
| `test_cursor.py` | HMAC cursor encode/decode/tamper | Unit |
| `test_ingest.py` | Dataset ingest (all formats, encoding, limits) | Unit + integration |
| `test_view.py` | View query, pagination, DSL filtering | Integration |
| `test_snapshots.py` | Snapshot create, diff (ADD/DEL/MOD) | Integration |
| `test_export.py` | Export formats, budget, pagination | Integration |

---

## Fixtures (`tests/fixtures/`)

### Data Files

| File | Format | Rows | Purpose |
|------|--------|------|---------|
| `small.jsonl` | JSONL | 5 | Basic ingest, schema inference |
| `large.jsonl` | JSONL | 500 | Pagination tests (exceeds default budget) |
| `sample.csv` | CSV | 10 | CSV ingest |
| `sample.tsv` | TSV | 10 | TSV ingest |
| `nested.json` | JSON array | 10 | JSON array ingest |
| `plain.txt` | Text | 20 lines | Text ingest (line-per-row) |
| `oversized.jsonl` | JSONL | — | >5 MB payload for `TOO_LARGE` test |
| `wide_rows.jsonl` | JSONL | 5 | Rows with many columns (50+) for `max_cells` |
| `unicode.jsonl` | JSONL | 5 | Non-ASCII content for encoding tests |

### Pytest Fixtures (Python)

| Fixture | Scope | Provides |
|---------|-------|----------|
| `db` | function | Fresh in-memory SQLite database, initialized with schema |
| `storage` | function | Storage layer wrapping `db` |
| `sample_dataset` | function | Pre-ingested 5-row JSONL dataset, returns `dataset_id` |
| `large_dataset` | function | Pre-ingested 500-row dataset for pagination |
| `snapshot_pair` | function | Two snapshots of a dataset (before/after mutation), returns `(sn_a, sn_b)` |
| `hmac_key` | session | Fixed HMAC key for reproducible cursor tests |

---

## test_budget.py

### Tests

| Test | Description |
|------|-------------|
| `test_budget_respects_max_chars` | Compile TSV from rows; verify `len(content) <= max_chars` for various budgets (100, 1000, 12000) |
| `test_budget_accounts_for_reserve` | Effective limit is `max_chars - reserve_chars`; content must not exceed it |
| `test_budget_max_rows_cap` | If budget allows 200 rows but `max_rows=50`, only 50 rows returned |
| `test_budget_max_cells_cap` | Wide dataset (50 cols x 100 rows = 5000 cells) capped at `max_cells=4000` |
| `test_budget_empty_dataset` | Empty dataset returns header-only TSV within budget |
| `test_budget_single_oversized_row` | Single row exceeding budget is truncated per-field to fit |
| `test_budget_exact_fit` | Rows that exactly fill the budget are included; one more would overflow |

---

## test_cursor.py

### Tests

| Test | Description |
|------|-------------|
| `test_cursor_encode_decode_roundtrip` | Encode payload, decode it back; verify fields match |
| `test_cursor_tampered_payload_rejected` | Modify base64 payload portion; decode must raise `BAD_CURSOR` |
| `test_cursor_tampered_signature_rejected` | Modify signature portion; decode must raise `BAD_CURSOR` |
| `test_cursor_wrong_key_rejected` | Encode with key A, decode with key B; must fail |
| `test_cursor_empty_payload` | Empty payload encodes/decodes correctly |
| `test_cursor_carries_canonical_query` | Cursor payload includes `dataset_id`, `query_hash`, `offset`; all recoverable |

---

## test_ingest.py

### Tests

| Test | Description |
|------|-------------|
| `test_ingest_jsonl` | Ingest `small.jsonl`; verify `row_count=5`, schema types correct |
| `test_ingest_json_array` | Ingest `nested.json`; verify `row_count=10` |
| `test_ingest_csv` | Ingest `sample.csv`; verify headers become schema fields |
| `test_ingest_tsv` | Ingest `sample.tsv`; verify tab-delimited parsing |
| `test_ingest_text` | Ingest `plain.txt`; verify each line becomes a row with field `line` |
| `test_ingest_gzip_encoding` | Ingest gzip-compressed payload with `content_encoding: gzip` |
| `test_ingest_base64_encoding` | Ingest base64-encoded payload with `content_encoding: base64` |
| `test_ingest_max_bytes_enforced` | Ingest `oversized.jsonl`; verify `TOO_LARGE` error before any parsing |
| `test_ingest_primary_key_used` | Ingest with `primary_key: "id"`; verify `row_id` matches `id` field |
| `test_ingest_primary_key_auto` | Ingest without primary key; verify auto-generated `r_` IDs |
| `test_ingest_schema_inference` | Verify number/bool/null/string types inferred correctly |
| `test_ingest_normalize_keys` | Keys with spaces/caps normalized to snake_case |
| `test_ingest_fts_fields` | Ingest with `fts_fields`; verify FTS table populated |
| `test_datasets_list` | After ingest, `list` returns the dataset |
| `test_datasets_get` | `get` returns metadata matching ingest input |
| `test_datasets_stats` | `stats` returns row count, schema, snapshot/view counts |
| `test_datasets_delete` | `delete` removes dataset and cascades to rows/snapshots/views |
| `test_datasets_delete_not_found` | Delete non-existent ID returns `NOT_FOUND` |

---

## test_view.py

### Tests

| Test | Description |
|------|-------------|
| `test_view_basic` | View over `sample_dataset`; verify TSV output with header |
| `test_view_select_subset` | Select only 2 of 3 columns; verify output columns match |
| `test_view_select_truncate` | `body:truncate(10)` produces values <=10 chars |
| `test_view_select_lower_upper` | `title:lower()` and `title:upper()` transform correctly |
| `test_view_select_len` | `body:len()` returns correct char counts |
| `test_view_where_eq` | Filter `status == "active"`; verify only matching rows |
| `test_view_where_in` | Filter `category in ["a","b"]`; verify subset |
| `test_view_where_comparison` | Filter `score > 5`; verify numeric comparison |
| `test_view_where_prefix` | Filter `title prefix "Hel"`; verify prefix match |
| `test_view_where_fts` | Filter `title ~ "search term"`; verify FTS match (requires FTS dataset) |
| `test_view_where_nested` | 3-level nested and/or; verify correct filtering |
| `test_view_where_max_depth` | 9-level nesting; verify `BAD_DSL` error |
| `test_view_order_asc_desc` | Order by field ascending and descending; verify sort |
| `test_view_pagination_complete` | Page through `large_dataset` collecting all cursors; concatenate pages; compare to full result |
| `test_view_pagination_budget_bound` | Each page `len(content) <= max_chars` |
| `test_view_cursor_rejects_tampered` | Modify cursor mid-pagination; verify `BAD_CURSOR` |
| `test_view_cursor_ignores_params` | Provide cursor + different select; verify cursor wins |
| `test_view_content_type_tsv` | Verify `content_type` is `text/tab-separated-values` |
| `test_view_default_budget` | Omit budget; verify defaults applied (12000/800) |
| `test_view_not_found` | View on non-existent dataset returns `NOT_FOUND` |

---

## test_snapshots.py

### Tests

| Test | Description |
|------|-------------|
| `test_snapshot_create` | Create snapshot; verify `snapshot_id`, `fingerprint`, `row_count` |
| `test_snapshot_create_deterministic` | Create two snapshots of unchanged data; verify same `fingerprint` |
| `test_snapshot_list` | List snapshots for dataset; verify count and IDs |
| `test_snapshot_get` | Get snapshot by ID; verify metadata |
| `test_snapshot_delete` | Delete snapshot; verify removed from list |
| `test_diff_add` | Snapshot A (rows 1,2), add row 3, snapshot B; diff shows `ADD 3` |
| `test_diff_del` | Snapshot A (rows 1,2,3), remove row 2, snapshot B; diff shows `DEL 2` |
| `test_diff_mod` | Snapshot A, modify row 1 title, snapshot B; diff shows `MOD 1` with `changed_fields=title` |
| `test_diff_mixed` | Combination of ADD+DEL+MOD in one diff |
| `test_diff_changed_fields_alphabetical` | Modify fields `z` and `a`; verify `changed_fields="a,z"` |
| `test_diff_unchanged_excluded` | Unchanged rows do not appear in diff |
| `test_diff_budget_enforced` | Diff on large dataset; verify `len(content) <= max_chars` |
| `test_diff_pagination` | Page through large diff; verify all ops included across pages |
| `test_diff_header_every_page` | Each page starts with the TSV header row |
| `test_diff_select_projection` | `select` limits which columns appear in diff output |
| `test_diff_ordering` | MOD rows first, then ADD, then DEL; sorted by primary key within each group |

---

## test_export.py

### Tests

| Test | Description |
|------|-------------|
| `test_export_tsv_dataset` | Export dataset as TSV; verify content type and format |
| `test_export_markdown_dataset` | Export dataset as markdown `report_table`; verify table format and metadata row |
| `test_export_yaml_dataset` | Export dataset as YAML; verify valid YAML output |
| `test_export_markdown_content_type` | Verify `content_type` is `text/markdown` |
| `test_export_budget_enforced` | Export large dataset with small budget; verify `len(content) <= max_chars` |
| `test_export_pagination` | Multi-page export; follow cursors; verify all rows included |
| `test_export_view_source` | Export from a stored view; verify output matches view query |
| `test_export_diff_source` | Export a diff result; verify diff format preserved |
| `test_export_not_found` | Export from non-existent source returns `NOT_FOUND` |

---

## Running Tests

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pytest -q
```

All tests use in-memory SQLite databases (`:memory:`) for isolation and speed. No filesystem or network access during tests.
