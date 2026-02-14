# Demo Calls Walkthrough

This walkthrough demonstrates the full Context Shaper workflow: **ingest data**, **query with budget-bounded views**, **create snapshots**, **compute diffs**, and **export in multiple formats**.

All examples use the MCP tool call format. When connected via Claude Code, the model constructs these calls automatically.

---

## Step 1: Ingest Data

Ingest the sample JSONL dataset with `primary_key: "id"` and FTS enabled on `title` and `body`.

**Tool call:**

```json
{
  "tool": "datasets",
  "args": {
    "action": "ingest",
    "input": {
      "type": "jsonl",
      "data": "{\"id\": \"1\", \"title\": \"Introduction to MCP\", \"author\": \"Alice\", \"score\": 85, \"tags\": \"mcp,intro\", \"body\": \"The Model Context Protocol defines how AI models interact with external tools and data sources.\"}\n{\"id\": \"2\", \"title\": \"Token Budgets in Practice\", \"author\": \"Bob\", \"score\": 92, \"tags\": \"tokens,budget\", \"body\": \"Controlling how many tokens a tool response consumes is critical for multi-step agent workflows.\"}\n{\"id\": \"3\", \"title\": \"TSV vs JSON for LLMs\", \"author\": \"Alice\", \"score\": 78, \"tags\": \"tsv,json,format\", \"body\": \"Tab-separated values use 2-3x fewer tokens than equivalent JSON, making TSV ideal for large result sets.\"}\n{\"id\": \"4\", \"title\": \"Snapshot Diffing Strategies\", \"author\": \"Charlie\", \"score\": 88, \"tags\": \"snapshots,diff\", \"body\": \"Delta-first design means agents ask what changed instead of re-reading entire datasets.\"}\n{\"id\": \"5\", \"title\": \"Cursor Pagination Deep Dive\", \"author\": \"Bob\", \"score\": 95, \"tags\": \"cursor,pagination\", \"body\": \"HMAC-signed cursors let the server control page size while preventing client-side tampering.\"}\n{\"id\": \"6\", \"title\": \"SQLite for MCP Servers\", \"author\": \"Charlie\", \"score\": 70, \"tags\": \"sqlite,storage\", \"body\": \"SQLite with WAL mode provides reliable single-file storage suitable for constrained VPS deployments.\"}\n{\"id\": \"7\", \"title\": \"Full-Text Search with FTS5\", \"author\": \"Alice\", \"score\": 82, \"tags\": \"fts,search\", \"body\": \"FTS5 enables fast text search across ingested datasets without external dependencies.\"}\n{\"id\": \"8\", \"title\": \"Building Fat Tools\", \"author\": \"Bob\", \"score\": 90, \"tags\": \"tools,design\", \"body\": \"Fewer tools with more actions reduces the cognitive load on the model and keeps the tool manifest small.\"}\n{\"id\": \"9\", \"title\": \"Export Formats Compared\", \"author\": \"Charlie\", \"score\": 75, \"tags\": \"export,markdown,yaml\", \"body\": \"TSV is default for data; Markdown report tables work well for human-readable summaries.\"}\n{\"id\": \"10\", \"title\": \"Security Boundaries in MCP\", \"author\": \"Alice\", \"score\": 91, \"tags\": \"security,mcp\", \"body\": \"An MCP server must not provide shell access, arbitrary file reads, or unbounded network fetch.\"}",
      "content_encoding": "identity"
    },
    "meta": {"title": "MCP Articles", "source": "sample.jsonl", "tags": ["demo"]},
    "options": {"primary_key": "id", "fts_fields": ["title", "body"]}
  }
}
```

**Response (abbreviated):**

```json
{
  "ok": true,
  "data": {
    "dataset_id": "ds_a1b2c3d4e5f6",
    "row_count": 10,
    "schema": [
      {"name": "id", "type": "string"},
      {"name": "title", "type": "string"},
      {"name": "author", "type": "string"},
      {"name": "score", "type": "number"},
      {"name": "tags", "type": "string"},
      {"name": "body", "type": "string"}
    ],
    "warnings": [],
    "next_suggested_call": {
      "tool": "view",
      "args": {"dataset_id": "ds_a1b2c3d4e5f6", "select": ["id", "title", "author"], "budget": {"max_chars": 8000}}
    }
  }
}
```

**What happened:** The 10-row JSONL payload was parsed, schema was inferred (6 fields), rows were stored compressed in SQLite, and an FTS5 index was built on `title` and `body`.

---

## Step 2: View with Column Projection and Budget

Request a TSV view with selected columns, sorted by score descending, with a tight budget.

**Tool call:**

```json
{
  "tool": "view",
  "args": {
    "dataset_id": "ds_a1b2c3d4e5f6",
    "select": ["id", "title", "author", "score"],
    "order": [{"field": "score", "dir": "desc"}],
    "budget": {"max_chars": 400, "reserve_chars": 50}
  }
}
```

**Response:**

```json
{
  "ok": true,
  "data": {
    "content_type": "text/tab-separated-values",
    "content": "id\ttitle\tauthor\tscore\n5\tCursor Pagination Deep Dive\tBob\t95\n2\tToken Budgets in Practice\tBob\t92\n10\tSecurity Boundaries in MCP\tAlice\t91\n8\tBuilding Fat Tools\tBob\t90\n4\tSnapshot Diffing Strategies\tCharlie\t88\n",
    "row_count_returned": 5,
    "estimated_chars": 225,
    "view_id": "vw_x1y2z3",
    "next_cursor": "eyJkYXRhc2V0X2lkIj...<signature>",
    "next_suggested_call": {
      "tool": "view",
      "args": {"dataset_id": "ds_a1b2c3d4e5f6", "cursor": "eyJkYXRhc2V0X2lkIj...<signature>"}
    }
  }
}
```

**What happened:** The budget (400 chars, 50 reserved) allowed 5 of 10 rows. The server returned a `next_cursor` to fetch the remaining 5 rows. Content is TSV -- compact and token-efficient.

---

## Step 3: Continue Paging with Cursor

Follow the `next_suggested_call` to get page 2.

**Tool call:**

```json
{
  "tool": "view",
  "args": {
    "dataset_id": "ds_a1b2c3d4e5f6",
    "cursor": "eyJkYXRhc2V0X2lkIj...<signature>"
  }
}
```

**Response:**

```json
{
  "ok": true,
  "data": {
    "content_type": "text/tab-separated-values",
    "content": "id\ttitle\tauthor\tscore\n1\tIntroduction to MCP\tAlice\t85\n7\tFull-Text Search with FTS5\tAlice\t82\n3\tTSV vs JSON for LLMs\tAlice\t78\n9\tExport Formats Compared\tCharlie\t75\n6\tSQLite for MCP Servers\tCharlie\t70\n",
    "row_count_returned": 5,
    "estimated_chars": 220,
    "view_id": "vw_x1y2z3",
    "next_cursor": null,
    "next_suggested_call": null
  }
}
```

**What happened:** `next_cursor` is `null` -- all 10 rows have been returned across two pages. Concatenating both pages (stripping the duplicate header on page 2) reproduces the full sorted result.

---

## Step 4: Filter with Full-Text Search

Find articles mentioning "token" using the `~` operator (FTS5 match).

**Tool call:**

```json
{
  "tool": "view",
  "args": {
    "dataset_id": "ds_a1b2c3d4e5f6",
    "select": ["id", "title", "body:truncate(60)"],
    "where": {"field": "body", "op": "~", "value": "token"}
  }
}
```

**Response:**

```json
{
  "ok": true,
  "data": {
    "content_type": "text/tab-separated-values",
    "content": "id\ttitle\tbody\n2\tToken Budgets in Practice\tControlling how many tokens a tool response consumes is cri\n3\tTSV vs JSON for LLMs\tTab-separated values use 2-3x fewer tokens than equivalent \n",
    "row_count_returned": 2,
    "estimated_chars": 178,
    "view_id": "vw_q9r8s7",
    "next_cursor": null,
    "next_suggested_call": null
  }
}
```

**What happened:** The FTS5 index was queried for "token", returning 2 matching rows. The `body` field was truncated to 60 chars via the `truncate(60)` select expression.

---

## Step 5: Create Snapshot A (Baseline)

Freeze the current dataset state.

**Tool call:**

```json
{
  "tool": "snapshots",
  "args": {
    "action": "create",
    "dataset_id": "ds_a1b2c3d4e5f6"
  }
}
```

**Response:**

```json
{
  "ok": true,
  "data": {
    "snapshot_id": "sn_snap_a123",
    "dataset_id": "ds_a1b2c3d4e5f6",
    "row_count": 10,
    "fingerprint": "sha256:9f86d081884c7d659a2feaa0c55ad015...",
    "created_at": "2026-02-14T10:00:00+00:00"
  }
}
```

---

## Step 6: Mutate the Dataset

*(In a real workflow, the agent or user would modify data between snapshots. For this demo, imagine rows are updated and added via the storage layer.)*

Changes made:
- **Row 2** updated: score changed from 92 to 99.
- **Row 6** deleted.
- **Row 11** added: `{"id": "11", "title": "New Article", "author": "Dave", "score": 55}`.

---

## Step 7: Create Snapshot B (After Changes)

**Tool call:**

```json
{
  "tool": "snapshots",
  "args": {
    "action": "create",
    "dataset_id": "ds_a1b2c3d4e5f6"
  }
}
```

**Response:**

```json
{
  "ok": true,
  "data": {
    "snapshot_id": "sn_snap_b456",
    "dataset_id": "ds_a1b2c3d4e5f6",
    "row_count": 10,
    "fingerprint": "sha256:d7a8fbb307d7809469ca9abcb0082e4f...",
    "created_at": "2026-02-14T10:05:00+00:00"
  }
}
```

**What happened:** Fingerprint changed because the dataset content changed.

---

## Step 8: Diff the Two Snapshots

Compare snapshot A (baseline) against snapshot B (current).

**Tool call:**

```json
{
  "tool": "snapshots",
  "args": {
    "action": "diff",
    "a": "sn_snap_a123",
    "b": "sn_snap_b456",
    "select": ["id", "title", "score"],
    "budget": {"max_chars": 2000, "reserve_chars": 200}
  }
}
```

**Response:**

```json
{
  "ok": true,
  "data": {
    "content_type": "text/tab-separated-values",
    "content": "op\tid\tchanged_fields\tid\ttitle\tscore\nMOD\t2\tscore\t2\tToken Budgets in Practice\t99\nADD\t11\t\t11\tNew Article\t55\nDEL\t6\t\t6\tSQLite for MCP Servers\t70\n",
    "row_count_returned": 3,
    "estimated_chars": 190,
    "next_cursor": null,
    "next_suggested_call": null
  }
}
```

**What happened:** The diff found 3 changes:
- **MOD** row 2: `changed_fields` shows `score` changed (from 92 to 99).
- **ADD** row 11: new article by Dave.
- **DEL** row 6: SQLite article was removed.

Rows are ordered MOD first, then ADD, then DEL -- each group sorted by id.

---

## Step 9: Export as Markdown Report Table

Export the full dataset as a Markdown table with metadata.

**Tool call:**

```json
{
  "tool": "export",
  "args": {
    "source": {"type": "dataset", "id": "ds_a1b2c3d4e5f6"},
    "format": {"type": "markdown", "style": "report_table"},
    "budget": {"max_chars": 4000, "reserve_chars": 200}
  }
}
```

**Response:**

```json
{
  "ok": true,
  "data": {
    "content_type": "text/markdown",
    "content": "## MCP Articles\n\n| id | title | author | score | tags | body |\n| --- | --- | --- | --- | --- | --- |\n| 1 | Introduction to MCP | Alice | 85 | mcp,intro | The Model Context Protocol... |\n| 2 | Token Budgets in Practice | Bob | 99 | tokens,budget | Controlling how many tokens... |\n...\n\n*10 of 10 rows, 6 columns*\n",
    "row_count_returned": 10,
    "estimated_chars": 1850,
    "next_cursor": null,
    "next_suggested_call": null
  }
}
```

**What happened:** The dataset was exported as a Markdown table with the `report_table` style, which adds a `## Title` heading and a row/column count footer. Output stayed within the 3800-char effective budget.

---

## Step 10: Export Snapshot as YAML

Export a specific snapshot's data in YAML format.

**Tool call:**

```json
{
  "tool": "export",
  "args": {
    "source": {"type": "snapshot", "id": "sn_snap_a123"},
    "format": {"type": "yaml"},
    "budget": {"max_chars": 3000, "reserve_chars": 200}
  }
}
```

**Response:**

```json
{
  "ok": true,
  "data": {
    "content_type": "text/yaml",
    "content": "- id: \"1\"\n  title: \"Introduction to MCP\"\n  author: \"Alice\"\n  score: 85\n  tags: \"mcp,intro\"\n  body: \"The Model Context Protocol...\"\n- id: \"2\"\n  title: \"Token Budgets in Practice\"\n  ...",
    "row_count_returned": 10,
    "estimated_chars": 2100,
    "next_cursor": null,
    "next_suggested_call": null
  }
}
```

---

## Summary

| Step | Tool | Action | Key Feature |
|------|------|--------|-------------|
| 1 | `datasets` | `ingest` | JSONL parsing, schema inference, FTS5 index |
| 2-3 | `view` | query + cursor | Budget-bounded TSV, cursor pagination |
| 4 | `view` | FTS query | `~` operator with `truncate()` select |
| 5 | `snapshots` | `create` | Point-in-time freeze with fingerprint |
| 6 | *(mutation)* | -- | Data changes between snapshots |
| 7 | `snapshots` | `create` | Second snapshot |
| 8 | `snapshots` | `diff` | ADD/DEL/MOD with changed_fields |
| 9 | `export` | markdown | `report_table` style with heading + footer |
| 10 | `export` | yaml | Snapshot data in YAML format |
