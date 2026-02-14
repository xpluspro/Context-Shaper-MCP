# DSL Specification

The Context Shaper MCP uses a structured, safe DSL for filtering (`where`) and projecting (`select`) data. No SQL string building is ever performed — all queries are expressed as JSON ASTs and validated before execution.

---

## 1. `where` — Filter AST

### Structure

A `where` clause is either a **compound node** or a **leaf predicate**.

#### Compound Node

```json
{"and": [<clause>, <clause>, ...]}
{"or":  [<clause>, <clause>, ...]}
```

- `and` / `or` arrays must contain at least 1 element.
- Nesting is recursive: each element can be another compound node or a leaf predicate.

#### Leaf Predicate

```json
{
  "field": "<field_name>",
  "op": "<operator>",
  "value": <json_value>
}
```

### Operators

| Op | Meaning | Value type | SQL equivalent |
|----|---------|-----------|----------------|
| `==` | Equals | primitive | `= ?` |
| `!=` | Not equals | primitive | `!= ?` |
| `>` | Greater than | number or string | `> ?` |
| `>=` | Greater or equal | number or string | `>= ?` |
| `<` | Less than | number or string | `< ?` |
| `<=` | Less or equal | number or string | `<= ?` |
| `in` | In set | array of primitives | `IN (?, ?, ...)` |
| `~` | Full-text search | string | FTS5 `MATCH ?` |
| `prefix` | Starts with | string | `LIKE ? || '%'` |

### Type Rules

- `value` must be a JSON primitive (string, number, boolean, null) for all ops except `in`.
- For `in`, `value` must be an array of primitives. Empty arrays match nothing.
- `~` (FTS) requires the dataset to have an FTS index on at least one field. If no FTS index exists, return `BAD_DSL` with message "FTS not available for this dataset".

### FTS Safety (`~` operator)

The `value` for `~` is passed to FTS5 `MATCH`. Before use:

1. Strip all FTS5 special characters: `*`, `"`, `(`, `)`, `+`, `-`, `^`, `NEAR`, `AND`, `OR`, `NOT`.
2. Collapse whitespace to single spaces.
3. Trim leading/trailing whitespace.
4. If the resulting string is empty, the predicate matches nothing (no error).

This ensures no query injection via FTS syntax.

### Validation Rules

| Rule | Default | Error |
|------|---------|-------|
| Max nesting depth | 8 | `BAD_DSL`: "where clause exceeds max nesting depth of 8" |
| `field` must exist in dataset schema | — | `BAD_DSL`: "unknown field: <name>" |
| `op` must be one of the allowed set | — | `BAD_DSL`: "unknown operator: <op>" |
| `value` type must match op requirements | — | `BAD_DSL`: "invalid value type for op <op>" |
| `and`/`or` arrays must be non-empty | — | `BAD_DSL`: "empty and/or clause" |
| Compound keys must be only `and` or `or` | — | `BAD_DSL`: "unknown clause key: <key>" |
| No extra keys in predicate (only field/op/value) | — | `BAD_DSL`: "unexpected keys in predicate: <keys>" |

### Examples

**Simple equality:**

```json
{"and": [{"field": "status", "op": "==", "value": "active"}]}
```

**Compound filter:**

```json
{
  "and": [
    {"field": "status", "op": "==", "value": "active"},
    {"or": [
      {"field": "priority", "op": ">=", "value": 5},
      {"field": "title", "op": "~", "value": "urgent"}
    ]}
  ]
}
```

**In-set filter:**

```json
{"and": [{"field": "category", "op": "in", "value": ["tech", "science", "health"]}]}
```

---

## 2. `select` — Column Projection

### Syntax

Each element in the `select` array is a string matching one of these patterns:

| Pattern | Meaning | Example |
|---------|---------|---------|
| `field` | Select field as-is | `"title"` |
| `alias:field` | Select field, rename to alias | `"name:title"` |
| `field:truncate(n)` | Truncate to n chars | `"body:truncate(200)"` |
| `field:lower()` | Lowercase | `"title:lower()"` |
| `field:upper()` | Uppercase | `"title:upper()"` |
| `field:len()` | String length (returns integer) | `"body:len()"` |
| `field:join(sep)` | Join array values with separator | `"tags:join(,)"` |

### Parsing Rules

1. Split on the **first** `:` to get `left` and `right`.
2. If `right` is absent or does not match a known transform pattern, treat the full string as a field name (field names may contain colons in theory, but this is discouraged).
3. Known transform patterns (regex):
   - `truncate\(\d+\)` — argument is a positive integer.
   - `lower\(\)`, `upper\(\)`, `len\(\)` — no arguments.
   - `join\(.+\)` — argument is the separator string (any non-empty string).
4. If `left` contains `:` and `right` is a known transform, `left` is the field name.
5. `alias:field` is recognized when `right` is a valid field name in the schema and `left` is not.

### Transform Semantics

| Transform | Input | Output | Notes |
|-----------|-------|--------|-------|
| `truncate(n)` | string | string `[:n]` | Applied **before** TSV emission. If value is null, output is empty. |
| `lower()` | string | lowercase string | |
| `upper()` | string | uppercase string | |
| `len()` | string | integer (char count) | Null values yield `0`. |
| `join(sep)` | array | string with elements joined by `sep` | Non-array values are returned as-is. Null yields empty. |

### Validation Rules

| Rule | Error |
|------|-------|
| Field must exist in dataset schema | `BAD_DSL`: "unknown field in select: <name>" |
| Transform must be one of the known set | `BAD_DSL`: "unknown transform: <transform>" |
| `truncate(n)` — n must be a positive integer | `BAD_DSL`: "truncate requires a positive integer argument" |
| Duplicate output column names not allowed | `BAD_DSL`: "duplicate column name: <name>" |

### Default Behavior

If `select` is omitted or empty, all columns from the dataset schema are returned in schema order.

---

## 3. `order` — Sort Specification

### Syntax

```json
[
  {"field": "updated_at", "dir": "desc"},
  {"field": "title", "dir": "asc"}
]
```

### Rules

- `field` must exist in the dataset schema.
- `dir` must be `"asc"` or `"desc"`. Defaults to `"asc"` if omitted.
- Multiple sort keys are applied in array order (primary, secondary, etc.).
- If `order` is omitted, rows are returned in insertion order (by `row_id`).

### Validation

| Rule | Error |
|------|-------|
| Field must exist in schema | `BAD_DSL`: "unknown field in order: <name>" |
| `dir` must be `asc` or `desc` | `BAD_DSL`: "invalid sort direction: <dir>" |
