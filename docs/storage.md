# Storage Specification

All persistent state is stored in a single SQLite database. This document defines the schema, configuration, compression, and hashing strategy.

---

## Database Configuration

| Setting | Value | Notes |
|---------|-------|-------|
| Journal mode | WAL | `PRAGMA journal_mode=WAL;` — enables concurrent reads during writes |
| Busy timeout | 5000 ms | `PRAGMA busy_timeout=5000;` — wait up to 5s for lock |
| Synchronous | NORMAL | `PRAGMA synchronous=NORMAL;` — safe with WAL mode |
| Foreign keys | ON | `PRAGMA foreign_keys=ON;` |
| DB path | `CS_DB_PATH` env var | Default: `./data/db.sqlite` |

The database file and parent directory are created on first start if they do not exist.

---

## Schema

### `datasets`

```sql
CREATE TABLE datasets (
    dataset_id  TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL,          -- ISO 8601 UTC
    meta_json   TEXT NOT NULL DEFAULT '{}',  -- {"title","source","tags"}
    schema_json TEXT NOT NULL DEFAULT '[]',  -- [{"name":"...","type":"..."},...]
    primary_key TEXT NOT NULL DEFAULT '_row_id'
);
```

### `rows`

```sql
CREATE TABLE rows (
    dataset_id  TEXT NOT NULL,
    row_id      TEXT NOT NULL,
    row_json    BLOB NOT NULL,          -- zlib-compressed JSON
    row_hash    TEXT NOT NULL,           -- sha256 hex
    updated_at  TEXT NOT NULL,           -- ISO 8601 UTC
    PRIMARY KEY (dataset_id, row_id),
    FOREIGN KEY (dataset_id) REFERENCES datasets(dataset_id) ON DELETE CASCADE
);

CREATE INDEX idx_rows_dataset ON rows(dataset_id);
```

### `fts_rows` (FTS5 virtual table, optional)

```sql
CREATE VIRTUAL TABLE fts_rows USING fts5(
    dataset_id,
    row_id,
    text,
    content='',                         -- contentless: we manage content ourselves
    tokenize='unicode61'
);
```

The FTS table is only populated when `options.fts_fields` is non-empty during ingest. The `text` column contains all specified FTS fields concatenated with space separators.

### `snapshots`

```sql
CREATE TABLE snapshots (
    snapshot_id TEXT PRIMARY KEY,
    dataset_id  TEXT NOT NULL,
    created_at  TEXT NOT NULL,           -- ISO 8601 UTC
    fingerprint TEXT NOT NULL,           -- sha256 hex
    FOREIGN KEY (dataset_id) REFERENCES datasets(dataset_id) ON DELETE CASCADE
);

CREATE INDEX idx_snapshots_dataset ON snapshots(dataset_id);
```

### `snapshot_rows`

```sql
CREATE TABLE snapshot_rows (
    snapshot_id TEXT NOT NULL,
    row_id      TEXT NOT NULL,
    row_hash    TEXT NOT NULL,           -- sha256 hex (copied from rows.row_hash at snapshot time)
    PRIMARY KEY (snapshot_id, row_id),
    FOREIGN KEY (snapshot_id) REFERENCES snapshots(snapshot_id) ON DELETE CASCADE
);
```

### `views`

```sql
CREATE TABLE views (
    view_id     TEXT PRIMARY KEY,
    dataset_id  TEXT NOT NULL,
    query_json  TEXT NOT NULL,           -- canonical JSON of {select,where,order,format}
    query_hash  TEXT NOT NULL,           -- sha256 of query_json
    created_at  TEXT NOT NULL,           -- ISO 8601 UTC
    FOREIGN KEY (dataset_id) REFERENCES datasets(dataset_id) ON DELETE CASCADE
);

CREATE INDEX idx_views_dataset ON views(dataset_id);
CREATE INDEX idx_views_query_hash ON views(query_hash);
```

---

## Row Compression

All row data is stored as **zlib-compressed JSON** in the `row_json` BLOB column.

- **Compress**: `zlib.compress(json.dumps(row, sort_keys=True, separators=(',',':')).encode('utf-8'))`
- **Decompress**: `json.loads(zlib.decompress(row_json))`
- Using `sort_keys=True` and compact separators ensures deterministic serialization, which is required for consistent hashing.

Why zlib: stdlib (no extra dependency), good compression for JSON, deterministic output for the same input.

---

## Hashing Strategy

### Row Hash

```
row_hash = sha256(canonical_json(row)).hexdigest()
```

Where `canonical_json(row)` is:

```python
json.dumps(row, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
```

This ensures:
- Key order is deterministic.
- No extra whitespace.
- Unicode is preserved (not escaped).
- The same logical row always produces the same hash.

### Snapshot Fingerprint

```
fingerprint = sha256(concat(sorted(row_hashes))).hexdigest()
```

Computation:
1. Collect all `row_hash` values from `snapshot_rows` for the given snapshot.
2. Sort them lexicographically.
3. Concatenate with no separator.
4. SHA-256 the result.

This allows fast equality comparison between snapshots without comparing row-by-row.

---

## ID Generation

All IDs are prefixed to indicate their type:

| Entity | Prefix | Example |
|--------|--------|---------|
| Dataset | `ds_` | `ds_a1b2c3d4` |
| Snapshot | `sn_` | `sn_e5f6g7h8` |
| View | `vw_` | `vw_x9y8z7w6` |
| Row (auto) | `r_` | `r_00000001` |

IDs are generated using `secrets.token_hex(8)` (16 hex chars) appended to the prefix, yielding 64 bits of entropy per ID.

Auto-generated row IDs (`r_` prefix) use zero-padded sequential integers within a dataset for deterministic ordering when no `primary_key` is specified.

---

## Ingest Transactions

Large ingests are chunked into bounded transactions to avoid long-held locks:

- **Chunk size**: 500 rows per transaction.
- Each chunk: `BEGIN IMMEDIATE` ... `INSERT` rows ... `COMMIT`.
- On failure mid-ingest: already-committed chunks persist; the dataset is left in a partial state with a warning in the response.
- The `row_count` in the response reflects the actual number of rows committed.

---

## Cascade Deletes

When a dataset is deleted:
- All `rows` for that dataset are removed (FK cascade).
- All `snapshots` and their `snapshot_rows` are removed (FK cascade).
- All `views` referencing that dataset are removed (FK cascade).
- FTS entries for that dataset are removed (manual delete since FTS5 contentless tables don't support FK).
