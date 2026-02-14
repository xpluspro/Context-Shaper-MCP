# Diff Format Specification

The `snapshots.diff` action produces a TSV output comparing two snapshots of the same dataset. This document defines the column layout, operation semantics, and output rules.

---

## Fixed Leading Columns

Every diff row begins with 3 fixed columns, followed by the user-projected columns from `select`.

| Position | Column | Type | Description |
|----------|--------|------|-------------|
| 1 | `op` | string | Operation: `ADD`, `DEL`, or `MOD` |
| 2 | `id` | string | Primary key value (or auto-generated `row_id`) |
| 3 | `changed_fields` | string | Comma-separated field names that changed (MOD only) |
| 4+ | projected columns | varies | Values from the **newer** snapshot (`b`) for ADD/MOD; from `a` for DEL |

---

## Operation Semantics

Given snapshot `a` (baseline) and snapshot `b` (current):

### `ADD`

Row exists in `b` but not in `a` (matched by primary key / `row_id`).

- `changed_fields`: empty string.
- Projected columns: values from `b`.

### `DEL`

Row exists in `a` but not in `b`.

- `changed_fields`: empty string.
- Projected columns: values from `a` (the deleted row).

### `MOD`

Row exists in both `a` and `b`, and `row_hash` differs.

- `changed_fields`: comma-separated list of field names whose values differ between `a` and `b`. Fields are compared after JSON deserialization. Order of field names is alphabetical.
- Projected columns: values from `b` (the newer version).

### Unchanged Rows

Rows where `row_hash` is identical in both snapshots are **not included** in the diff output.

---

## Row Ordering

Diff rows are output in the following order:

1. `MOD` rows — sorted by primary key ascending.
2. `ADD` rows — sorted by primary key ascending.
3. `DEL` rows — sorted by primary key ascending.

This ordering ensures deterministic, reproducible output for pagination continuity.

---

## TSV Output Format

### Header Row

When `format.header` is `true` (default), the first row is the header:

```
op	id	changed_fields	title	updated_at	body
```

### Data Rows

```
MOD	1	title,body	Updated Title	2026-02-01	New body text
ADD	3		New Article	2026-02-14	Article body
DEL	2
```

**Rules:**
- Tab character (`\t`) separates columns.
- Newline (`\n`) terminates each row.
- Null values are represented as empty strings.
- Embedded tabs in values are replaced with spaces.
- Embedded newlines in values are replaced with spaces.
- No quoting is applied (TSV convention).

---

## Budget and Pagination

Diff output is subject to the same budget rules as `view`:

- `len(content) <= budget.max_chars`
- `reserve_chars` is subtracted before filling content.
- `max_rows` caps the number of diff rows per page.
- If the full diff exceeds the budget, a `next_cursor` is returned.
- The cursor is HMAC-signed and carries the canonical diff query (snapshot IDs, select, format, budget, offset).
- When `cursor` is provided to a subsequent call, all other parameters are ignored (the cursor is authoritative).

### Pagination Continuity

- The header row is included on **every page** (it does not count toward `max_rows`).
- Concatenating all pages (after stripping duplicate headers from pages 2+) reproduces the full diff.

---

## `changed_fields` Computation

For `MOD` rows, `changed_fields` is computed as follows:

1. Decompress `row_json` from both snapshots for the matching `row_id`.
2. Parse both as JSON objects.
3. Compare each field value using JSON equality (type-sensitive: `1` != `"1"`).
4. Collect field names where values differ.
5. Sort field names alphabetically.
6. Join with `,` (no spaces).

If the row has fields in `b` that do not exist in `a`, those are included as changed. If fields exist in `a` but not in `b`, those are also included.

---

## Example

Given:
- Snapshot `a`: rows `{id:1, title:"Hello", score:10}`, `{id:2, title:"World", score:20}`
- Snapshot `b`: rows `{id:1, title:"Hi", score:10}`, `{id:3, title:"New", score:30}`

Diff with `select: ["id", "title", "score"]`:

```
op	id	changed_fields	title	score
MOD	1	title	Hi	10
ADD	3		New	30
DEL	2		World	20
```
