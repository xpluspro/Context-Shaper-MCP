# Tool API Specification

All tools share a common envelope and budget model. This document defines the exact request/response schemas for each of the 4 tools.

---

## Envelope (all tools)

### Success

```json
{"ok": true, "data": {...}}
```

### Failure

```json
{
  "ok": false,
  "error": {
    "code": "BAD_REQUEST|TOO_LARGE|BAD_CURSOR|BAD_DSL|NOT_FOUND|INTERNAL",
    "message": "Short, budget-safe description",
    "details": {}
  }
}
```

Error codes:

| Code | When |
|------|------|
| `BAD_REQUEST` | Missing/invalid params, unsupported action |
| `TOO_LARGE` | Payload exceeds `max_bytes` |
| `BAD_CURSOR` | HMAC verification failed or cursor expired |
| `BAD_DSL` | Invalid where/select expression, nesting too deep |
| `NOT_FOUND` | Dataset, snapshot, or view ID does not exist |
| `INTERNAL` | Unexpected server error (no details leaked) |

---

## Budget Object

Included in any tool call that produces content output.

```json
{
  "max_chars": 12000,
  "max_rows": 200,
  "max_cells": 4000,
  "reserve_chars": 800
}
```

**Rules:**
- `len(content) <= max_chars` — hard guarantee.
- `reserve_chars` is subtracted from `max_chars` to leave room for envelope metadata. Effective content limit = `max_chars - reserve_chars`.
- `max_rows` and `max_cells` are safety caps applied independently.
- Defaults: `max_chars=12000`, `reserve_chars=800`, `max_rows=200`, `max_cells=4000`.

---

## Tool 1: `datasets`

Single tool for ingest + management. 5 actions.

### Request Schema

```json
{
  "action": "ingest|list|get|stats|delete",
  "dataset_id": "ds_...",
  "input": {
    "type": "jsonl|json|csv|tsv|text",
    "data": "<string payload>",
    "content_encoding": "identity|gzip|base64"
  },
  "meta": {
    "title": "My Dataset",
    "source": "manual paste",
    "tags": ["demo"]
  },
  "options": {
    "max_bytes": 5242880,
    "primary_key": "id",
    "infer_schema": true,
    "normalize_keys": true,
    "fts_fields": ["title", "body"]
  }
}
```

**Field requirements by action:**

| Field | ingest | list | get | stats | delete |
|-------|--------|------|-----|-------|--------|
| `action` | req | req | req | req | req |
| `dataset_id` | — | — | req | req | req |
| `input` | req | — | — | — | — |
| `meta` | opt | — | — | — | — |
| `options` | opt | — | — | — | — |

### Action: `ingest`

Parses `input.data` according to `input.type`, stores rows in SQLite, returns metadata.

**Example request:**

```json
{
  "action": "ingest",
  "input": {
    "type": "jsonl",
    "data": "{\"id\":\"1\",\"title\":\"Hello\",\"body\":\"world\"}\n{\"id\":\"2\",\"title\":\"Foo\",\"body\":\"bar\"}",
    "content_encoding": "identity"
  },
  "meta": {"title": "Sample articles"},
  "options": {"primary_key": "id", "fts_fields": ["title", "body"]}
}
```

**Example response:**

```json
{
  "ok": true,
  "data": {
    "dataset_id": "ds_a1b2c3d4",
    "row_count": 2,
    "schema": [
      {"name": "id", "type": "string"},
      {"name": "title", "type": "string"},
      {"name": "body", "type": "string"}
    ],
    "warnings": [],
    "next_suggested_call": {
      "tool": "view",
      "args": {
        "dataset_id": "ds_a1b2c3d4",
        "select": ["id", "title"],
        "budget": {"max_chars": 8000}
      }
    }
  }
}
```

### Action: `list`

**Example request:**

```json
{"action": "list"}
```

**Example response:**

```json
{
  "ok": true,
  "data": {
    "datasets": [
      {
        "dataset_id": "ds_a1b2c3d4",
        "title": "Sample articles",
        "row_count": 2,
        "created_at": "2026-02-14T10:00:00Z"
      }
    ]
  }
}
```

### Action: `get`

**Example request:**

```json
{"action": "get", "dataset_id": "ds_a1b2c3d4"}
```

**Example response:**

```json
{
  "ok": true,
  "data": {
    "dataset_id": "ds_a1b2c3d4",
    "title": "Sample articles",
    "source": "manual paste",
    "tags": ["demo"],
    "row_count": 2,
    "schema": [
      {"name": "id", "type": "string"},
      {"name": "title", "type": "string"},
      {"name": "body", "type": "string"}
    ],
    "primary_key": "id",
    "created_at": "2026-02-14T10:00:00Z"
  }
}
```

### Action: `stats`

**Example request:**

```json
{"action": "stats", "dataset_id": "ds_a1b2c3d4"}
```

**Example response:**

```json
{
  "ok": true,
  "data": {
    "dataset_id": "ds_a1b2c3d4",
    "row_count": 2,
    "schema": [
      {"name": "id", "type": "string"},
      {"name": "title", "type": "string"},
      {"name": "body", "type": "string"}
    ],
    "snapshot_count": 1,
    "view_count": 3,
    "storage_bytes": 1024,
    "has_fts": true,
    "fts_fields": ["title", "body"]
  }
}
```

### Action: `delete`

**Example request:**

```json
{"action": "delete", "dataset_id": "ds_a1b2c3d4"}
```

**Example response:**

```json
{
  "ok": true,
  "data": {
    "deleted": "ds_a1b2c3d4",
    "rows_removed": 2,
    "snapshots_removed": 1,
    "views_removed": 3
  }
}
```

---

## Tool 2: `view`

Produces budget-bounded, cursor-paginated TSV content.

### Request Schema

```json
{
  "dataset_id": "ds_...",
  "select": ["id", "title", "updated_at", "body:truncate(200)"],
  "where": {"and": [{"field": "title", "op": "~", "value": "MCP"}]},
  "order": [{"field": "updated_at", "dir": "desc"}],
  "format": {"type": "tsv", "header": true},
  "budget": {"max_chars": 12000, "max_rows": 100, "reserve_chars": 800},
  "cursor": null
}
```

**Fields:**

| Field | Required | Notes |
|-------|----------|-------|
| `dataset_id` | yes | Target dataset |
| `select` | no | Column projection + transforms; defaults to all columns |
| `where` | no | Filter AST (see docs/dsl.md) |
| `order` | no | Sort specification |
| `format` | no | Defaults to `{"type": "tsv", "header": true}` |
| `budget` | no | Defaults to `{max_chars: 12000, max_rows: 200, max_cells: 4000, reserve_chars: 800}` |
| `cursor` | no | Opaque HMAC-signed cursor from previous page |

**Hard rules:**
- When `cursor` is provided, all other fields (except `dataset_id`) are ignored. The cursor carries the canonical query.
- Server determines page size by fitting rows into `max_chars - reserve_chars`.

### Example Response

```json
{
  "ok": true,
  "data": {
    "content_type": "text/tab-separated-values",
    "content": "id\ttitle\tupdated_at\tbody\n1\tHello\t2026-02-01\tworld\n2\tFoo\t2026-02-10\tbar\n",
    "row_count_returned": 2,
    "estimated_chars": 68,
    "view_id": "vw_x9y8z7",
    "next_cursor": null,
    "next_suggested_call": null
  }
}
```

### Example: Paginated Response (page 1)

```json
{
  "ok": true,
  "data": {
    "content_type": "text/tab-separated-values",
    "content": "id\ttitle\n1\tFirst article\n2\tSecond article\n...",
    "row_count_returned": 57,
    "estimated_chars": 11340,
    "view_id": "vw_x9y8z7",
    "next_cursor": "eyJkYXRhc2V0X2lkIjoiZHNfYTFi....<signature>",
    "next_suggested_call": {
      "tool": "view",
      "args": {
        "dataset_id": "ds_a1b2c3d4",
        "cursor": "eyJkYXRhc2V0X2lkIjoiZHNfYTFi....<signature>"
      }
    }
  }
}
```

---

## Tool 3: `snapshots`

Manages point-in-time snapshots and computes diffs between them.

### Request Schema

```json
{
  "action": "create|diff|get|list|delete",
  "dataset_id": "ds_...",
  "snapshot_id": "sn_...",
  "a": "sn_...",
  "b": "sn_...",
  "mode": "row",
  "select": ["id", "title", "updated_at"],
  "format": {"type": "tsv", "header": true},
  "budget": {"max_chars": 14000, "max_rows": 200, "reserve_chars": 800},
  "cursor": null
}
```

**Field requirements by action:**

| Field | create | diff | get | list | delete |
|-------|--------|------|-----|------|--------|
| `action` | req | req | req | req | req |
| `dataset_id` | req | — | — | req | — |
| `snapshot_id` | — | — | req | — | req |
| `a`, `b` | — | req | — | — | — |
| `mode` | — | opt | — | — | — |
| `select` | — | opt | — | — | — |
| `format` | — | opt | — | — | — |
| `budget` | — | opt | — | — | — |
| `cursor` | — | opt | — | — | — |

### Action: `create`

**Example request:**

```json
{"action": "create", "dataset_id": "ds_a1b2c3d4"}
```

**Example response:**

```json
{
  "ok": true,
  "data": {
    "snapshot_id": "sn_e5f6g7h8",
    "dataset_id": "ds_a1b2c3d4",
    "row_count": 2,
    "fingerprint": "sha256:abc123...",
    "created_at": "2026-02-14T10:05:00Z",
    "next_suggested_call": {
      "tool": "snapshots",
      "args": {"action": "list", "dataset_id": "ds_a1b2c3d4"}
    }
  }
}
```

### Action: `diff`

**Example request:**

```json
{
  "action": "diff",
  "a": "sn_e5f6g7h8",
  "b": "sn_j1k2l3m4",
  "select": ["id", "title", "updated_at"],
  "format": {"type": "tsv", "header": true},
  "budget": {"max_chars": 14000, "reserve_chars": 800}
}
```

**Example response:**

```json
{
  "ok": true,
  "data": {
    "content_type": "text/tab-separated-values",
    "content": "op\tid\tchanged_fields\ttitle\tupdated_at\nMOD\t1\ttitle\tUpdated Hello\t2026-02-01\nADD\t3\t\tNew Article\t2026-02-14\nDEL\t2\t\t\t\n",
    "row_count_returned": 3,
    "estimated_chars": 140,
    "next_cursor": null,
    "next_suggested_call": null
  }
}
```

See `docs/diff-format.md` for full diff column semantics.

### Action: `list`

**Example request:**

```json
{"action": "list", "dataset_id": "ds_a1b2c3d4"}
```

**Example response:**

```json
{
  "ok": true,
  "data": {
    "snapshots": [
      {
        "snapshot_id": "sn_e5f6g7h8",
        "dataset_id": "ds_a1b2c3d4",
        "row_count": 2,
        "fingerprint": "sha256:abc123...",
        "created_at": "2026-02-14T10:05:00Z"
      }
    ]
  }
}
```

### Action: `get`

**Example request:**

```json
{"action": "get", "snapshot_id": "sn_e5f6g7h8"}
```

**Example response:**

```json
{
  "ok": true,
  "data": {
    "snapshot_id": "sn_e5f6g7h8",
    "dataset_id": "ds_a1b2c3d4",
    "row_count": 2,
    "fingerprint": "sha256:abc123...",
    "created_at": "2026-02-14T10:05:00Z"
  }
}
```

### Action: `delete`

**Example request:**

```json
{"action": "delete", "snapshot_id": "sn_e5f6g7h8"}
```

**Example response:**

```json
{
  "ok": true,
  "data": {
    "deleted": "sn_e5f6g7h8",
    "rows_removed": 2
  }
}
```

---

## Tool 4: `export`

Re-formats data from any source into TSV, YAML, or Markdown with budget bounds.

### Request Schema

```json
{
  "source": {
    "type": "dataset|view|diff|snapshot",
    "id": "ds_...|vw_...|sn_..."
  },
  "format": {
    "type": "tsv|yaml|markdown",
    "style": "report_table|plain"
  },
  "budget": {"max_chars": 16000, "reserve_chars": 800},
  "cursor": null
}
```

**Fields:**

| Field | Required | Notes |
|-------|----------|-------|
| `source` | yes | Type + ID of the data source |
| `format` | no | Defaults to `{"type": "tsv", "style": "plain"}` |
| `budget` | no | Defaults to `{max_chars: 16000, reserve_chars: 800}` |
| `cursor` | no | Opaque HMAC-signed cursor from previous page |

**Source types:**
- `dataset`: exports all rows from a dataset.
- `view`: exports the result of a stored view query.
- `diff`: exports a previously computed diff (requires a stored diff reference).
- `snapshot`: exports the rows captured in a snapshot.

### Example: Markdown Export

**Request:**

```json
{
  "source": {"type": "dataset", "id": "ds_a1b2c3d4"},
  "format": {"type": "markdown", "style": "report_table"},
  "budget": {"max_chars": 4000, "reserve_chars": 400}
}
```

**Response:**

```json
{
  "ok": true,
  "data": {
    "content_type": "text/markdown",
    "content": "## Dataset: Sample articles\n\n| id | title | body |\n|----|-------|------|\n| 1 | Hello | world |\n| 2 | Foo | bar |\n\n*2 rows, 3 columns*\n",
    "row_count_returned": 2,
    "estimated_chars": 142,
    "next_cursor": null,
    "next_suggested_call": null
  }
}
```

### Example: Paginated TSV Export

**Response (page 1):**

```json
{
  "ok": true,
  "data": {
    "content_type": "text/tab-separated-values",
    "content": "id\ttitle\tbody\n1\tHello\tworld\n...",
    "row_count_returned": 50,
    "estimated_chars": 15200,
    "next_cursor": "eyJ0eXBlIjoiZXhwb3J0Ii...<signature>",
    "next_suggested_call": {
      "tool": "export",
      "args": {
        "source": {"type": "dataset", "id": "ds_a1b2c3d4"},
        "cursor": "eyJ0eXBlIjoiZXhwb3J0Ii...<signature>"
      }
    }
  }
}
```
