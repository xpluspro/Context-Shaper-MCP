"""SQLite storage layer — schema init, row access, ingest, FTS5."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import zlib
from datetime import datetime, timezone
from typing import Any


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS datasets (
    dataset_id  TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL,
    meta_json   TEXT NOT NULL DEFAULT '{}',
    schema_json TEXT NOT NULL DEFAULT '[]',
    primary_key TEXT NOT NULL DEFAULT '_row_id',
    fts_fields_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS rows (
    dataset_id  TEXT NOT NULL,
    row_id      TEXT NOT NULL,
    row_json    BLOB NOT NULL,
    row_hash    TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (dataset_id, row_id),
    FOREIGN KEY (dataset_id) REFERENCES datasets(dataset_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_rows_dataset ON rows(dataset_id);

CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id TEXT PRIMARY KEY,
    dataset_id  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    FOREIGN KEY (dataset_id) REFERENCES datasets(dataset_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_snapshots_dataset ON snapshots(dataset_id);

CREATE TABLE IF NOT EXISTS snapshot_rows (
    snapshot_id TEXT NOT NULL,
    row_id      TEXT NOT NULL,
    row_hash    TEXT NOT NULL,
    row_json    BLOB NOT NULL,
    PRIMARY KEY (snapshot_id, row_id),
    FOREIGN KEY (snapshot_id) REFERENCES snapshots(snapshot_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS views (
    view_id     TEXT PRIMARY KEY,
    dataset_id  TEXT NOT NULL,
    query_json  TEXT NOT NULL,
    query_hash  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    FOREIGN KEY (dataset_id) REFERENCES datasets(dataset_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_views_dataset ON views(dataset_id);
CREATE INDEX IF NOT EXISTS idx_views_query_hash ON views(query_hash);
"""

_FTS_TABLE_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS fts_rows USING fts5(
    dataset_id,
    row_id,
    text,
    tokenize='unicode61'
);
"""

INGEST_CHUNK_SIZE = 500


def canonical_json(row: dict) -> str:
    return json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def row_hash(row: dict) -> str:
    return hashlib.sha256(canonical_json(row).encode("utf-8")).hexdigest()


def compress_row(row: dict) -> bytes:
    return zlib.compress(canonical_json(row).encode("utf-8"))


def decompress_row(blob: bytes) -> dict:
    return json.loads(zlib.decompress(blob))


def generate_id(prefix: str) -> str:
    return f"{prefix}{secrets.token_hex(8)}"


def _infer_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if value is None:
        return "null"
    return "string"


def infer_schema(rows: list[dict]) -> list[dict]:
    """Infer schema deterministically from the first row.

    Scans further rows only to upgrade 'null' types.
    """
    if not rows:
        return []
    first = rows[0]
    schema: dict[str, str] = {}
    for key in first:
        schema[key] = _infer_type(first[key])

    # Upgrade null types by scanning subsequent rows
    null_fields = {k for k, v in schema.items() if v == "null"}
    if null_fields:
        for row in rows[1:]:
            for f in list(null_fields):
                val = row.get(f)
                if val is not None:
                    schema[f] = _infer_type(val)
                    null_fields.discard(f)
            if not null_fields:
                break

    return [{"name": k, "type": schema[k]} for k in first]


class Storage:
    """Thin wrapper around a SQLite connection with schema init."""

    def __init__(self, db_path: str = ":memory:"):
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA busy_timeout=5000;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self.conn.executescript(_SCHEMA_SQL)
        self.conn.executescript(_FTS_TABLE_SQL)

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------
    # Dataset helpers
    # ------------------------------------------------------------------

    def dataset_exists(self, dataset_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM datasets WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()
        return row is not None

    def get_dataset_schema(self, dataset_id: str) -> list[dict]:
        row = self.conn.execute(
            "SELECT schema_json FROM datasets WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()
        if row is None:
            return []
        return json.loads(row["schema_json"])

    def get_dataset_primary_key(self, dataset_id: str) -> str:
        row = self.conn.execute(
            "SELECT primary_key FROM datasets WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()
        if row is None:
            return "_row_id"
        return row["primary_key"]

    def get_dataset(self, dataset_id: str) -> dict | None:
        """Return full dataset metadata or None."""
        row = self.conn.execute(
            "SELECT * FROM datasets WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()
        if row is None:
            return None
        meta = json.loads(row["meta_json"])
        return {
            "dataset_id": row["dataset_id"],
            "title": meta.get("title", ""),
            "source": meta.get("source", ""),
            "tags": meta.get("tags", []),
            "row_count": self.count_rows(dataset_id),
            "schema": json.loads(row["schema_json"]),
            "primary_key": row["primary_key"],
            "created_at": row["created_at"],
        }

    def list_datasets(self) -> list[dict]:
        """Return summary info for all datasets."""
        cursor = self.conn.execute(
            "SELECT dataset_id, created_at, meta_json FROM datasets ORDER BY created_at DESC"
        )
        result = []
        for row in cursor:
            meta = json.loads(row["meta_json"])
            result.append({
                "dataset_id": row["dataset_id"],
                "title": meta.get("title", ""),
                "row_count": self.count_rows(row["dataset_id"]),
                "created_at": row["created_at"],
            })
        return result

    def dataset_stats(self, dataset_id: str) -> dict | None:
        """Return stats for a dataset."""
        ds = self.conn.execute(
            "SELECT * FROM datasets WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()
        if ds is None:
            return None
        snap_count = self.conn.execute(
            "SELECT COUNT(*) as cnt FROM snapshots WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()["cnt"]
        view_count = self.conn.execute(
            "SELECT COUNT(*) as cnt FROM views WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()["cnt"]
        storage_bytes = self.conn.execute(
            "SELECT COALESCE(SUM(LENGTH(row_json)), 0) as total FROM rows WHERE dataset_id = ?",
            (dataset_id,),
        ).fetchone()["total"]
        fts_fields = json.loads(ds["fts_fields_json"])
        return {
            "dataset_id": dataset_id,
            "row_count": self.count_rows(dataset_id),
            "schema": json.loads(ds["schema_json"]),
            "snapshot_count": snap_count,
            "view_count": view_count,
            "storage_bytes": storage_bytes,
            "has_fts": len(fts_fields) > 0,
            "fts_fields": fts_fields,
        }

    def delete_dataset(self, dataset_id: str) -> dict | None:
        """Delete a dataset and cascade. Returns counts or None if not found."""
        if not self.dataset_exists(dataset_id):
            return None
        row_count = self.count_rows(dataset_id)
        snap_count = self.conn.execute(
            "SELECT COUNT(*) as cnt FROM snapshots WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()["cnt"]
        view_count = self.conn.execute(
            "SELECT COUNT(*) as cnt FROM views WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()["cnt"]
        # FTS cleanup (not auto-cascaded)
        self.conn.execute(
            "DELETE FROM fts_rows WHERE dataset_id = ?", (dataset_id,)
        )
        # FK cascade handles rows, snapshots, snapshot_rows, views
        self.conn.execute("DELETE FROM datasets WHERE dataset_id = ?", (dataset_id,))
        self.conn.commit()
        return {
            "deleted": dataset_id,
            "rows_removed": row_count,
            "snapshots_removed": snap_count,
            "views_removed": view_count,
        }

    # ------------------------------------------------------------------
    # FTS
    # ------------------------------------------------------------------

    def has_fts(self, dataset_id: str) -> bool:
        row = self.conn.execute(
            "SELECT fts_fields_json FROM datasets WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()
        if row is None:
            return False
        fields = json.loads(row["fts_fields_json"])
        return len(fields) > 0

    def search_fts(self, dataset_id: str, query: str) -> set[str]:
        """Return set of row_ids matching the FTS query for a dataset."""
        if not query.strip():
            return set()
        cursor = self.conn.execute(
            "SELECT row_id FROM fts_rows WHERE dataset_id = ? AND fts_rows MATCH ?",
            (dataset_id, query),
        )
        return {r["row_id"] for r in cursor}

    # ------------------------------------------------------------------
    # Row queries
    # ------------------------------------------------------------------

    def count_rows(self, dataset_id: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) as cnt FROM rows WHERE dataset_id = ?", (dataset_id,)
        ).fetchone()
        return row["cnt"]

    def fetch_rows(
        self,
        dataset_id: str,
        where_sql: str = "",
        where_params: list | None = None,
        order_sql: str = "",
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict]:
        """Fetch decompressed rows from a dataset."""
        sql = "SELECT row_id, row_json FROM rows WHERE dataset_id = ?"
        params: list[Any] = [dataset_id]

        if where_sql:
            sql += f" AND ({where_sql})"
            params.extend(where_params or [])

        if order_sql:
            sql += f" ORDER BY {order_sql}"
        else:
            sql += " ORDER BY row_id"

        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        elif offset:
            sql += " LIMIT -1 OFFSET ?"
            params.append(offset)

        cursor = self.conn.execute(sql, params)
        return [decompress_row(r["row_json"]) for r in cursor]

    def fetch_row_ids(
        self,
        dataset_id: str,
        row_ids: set[str] | None = None,
    ) -> list[dict]:
        """Fetch decompressed rows, optionally filtered to a set of row_ids."""
        if row_ids is not None:
            if not row_ids:
                return []
            placeholders = ",".join("?" for _ in row_ids)
            sql = f"SELECT row_json FROM rows WHERE dataset_id = ? AND row_id IN ({placeholders}) ORDER BY row_id"
            params: list[Any] = [dataset_id] + list(row_ids)
        else:
            sql = "SELECT row_json FROM rows WHERE dataset_id = ? ORDER BY row_id"
            params = [dataset_id]
        cursor = self.conn.execute(sql, params)
        return [decompress_row(r["row_json"]) for r in cursor]

    def total_matching_rows(
        self,
        dataset_id: str,
        where_sql: str = "",
        where_params: list | None = None,
    ) -> int:
        sql = "SELECT COUNT(*) as cnt FROM rows WHERE dataset_id = ?"
        params: list[Any] = [dataset_id]
        if where_sql:
            sql += f" AND ({where_sql})"
            params.extend(where_params or [])
        row = self.conn.execute(sql, params).fetchone()
        return row["cnt"]

    # ------------------------------------------------------------------
    # View persistence
    # ------------------------------------------------------------------

    def save_view(self, view_id: str, dataset_id: str, query_json: str, query_hash: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "INSERT OR IGNORE INTO views (view_id, dataset_id, query_json, query_hash, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (view_id, dataset_id, query_json, query_hash, now),
        )
        self.conn.commit()

    def get_view(self, view_id: str) -> dict | None:
        """Return view metadata or None."""
        row = self.conn.execute(
            "SELECT * FROM views WHERE view_id = ?", (view_id,)
        ).fetchone()
        if row is None:
            return None
        return {
            "view_id": row["view_id"],
            "dataset_id": row["dataset_id"],
            "query_json": row["query_json"],
            "query_hash": row["query_hash"],
            "created_at": row["created_at"],
        }

    # ------------------------------------------------------------------
    # Snapshots
    # ------------------------------------------------------------------

    def snapshot_exists(self, snapshot_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)
        ).fetchone()
        return row is not None

    def create_snapshot(self, dataset_id: str) -> dict:
        """Create a point-in-time snapshot of a dataset.

        Copies row_id, row_hash, and row_json into snapshot_rows.
        Computes fingerprint = sha256(sorted row_hashes joined).
        Returns snapshot metadata dict.
        """
        snapshot_id = generate_id("sn_")
        now = datetime.now(timezone.utc).isoformat()

        # Fetch current rows
        cursor = self.conn.execute(
            "SELECT row_id, row_hash, row_json FROM rows WHERE dataset_id = ? ORDER BY row_id",
            (dataset_id,),
        )
        rows_list = list(cursor)
        row_count = len(rows_list)

        # Compute fingerprint from sorted hashes
        sorted_hashes = sorted(r["row_hash"] for r in rows_list)
        fp_input = "".join(sorted_hashes)
        fingerprint = "sha256:" + hashlib.sha256(fp_input.encode("utf-8")).hexdigest()

        # Insert snapshot record
        self.conn.execute(
            "INSERT INTO snapshots (snapshot_id, dataset_id, created_at, fingerprint) "
            "VALUES (?, ?, ?, ?)",
            (snapshot_id, dataset_id, now, fingerprint),
        )

        # Copy rows into snapshot_rows
        for r in rows_list:
            self.conn.execute(
                "INSERT INTO snapshot_rows (snapshot_id, row_id, row_hash, row_json) "
                "VALUES (?, ?, ?, ?)",
                (snapshot_id, r["row_id"], r["row_hash"], bytes(r["row_json"])),
            )
        self.conn.commit()

        return {
            "snapshot_id": snapshot_id,
            "dataset_id": dataset_id,
            "row_count": row_count,
            "fingerprint": fingerprint,
            "created_at": now,
        }

    def get_snapshot(self, snapshot_id: str) -> dict | None:
        """Return snapshot metadata or None."""
        row = self.conn.execute(
            "SELECT * FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)
        ).fetchone()
        if row is None:
            return None
        row_count = self.conn.execute(
            "SELECT COUNT(*) as cnt FROM snapshot_rows WHERE snapshot_id = ?",
            (snapshot_id,),
        ).fetchone()["cnt"]
        return {
            "snapshot_id": row["snapshot_id"],
            "dataset_id": row["dataset_id"],
            "row_count": row_count,
            "fingerprint": row["fingerprint"],
            "created_at": row["created_at"],
        }

    def list_snapshots(self, dataset_id: str) -> list[dict]:
        """Return snapshots for a dataset, newest first."""
        cursor = self.conn.execute(
            "SELECT snapshot_id, dataset_id, created_at, fingerprint "
            "FROM snapshots WHERE dataset_id = ? ORDER BY created_at DESC",
            (dataset_id,),
        )
        result = []
        for row in cursor:
            row_count = self.conn.execute(
                "SELECT COUNT(*) as cnt FROM snapshot_rows WHERE snapshot_id = ?",
                (row["snapshot_id"],),
            ).fetchone()["cnt"]
            result.append({
                "snapshot_id": row["snapshot_id"],
                "dataset_id": row["dataset_id"],
                "row_count": row_count,
                "fingerprint": row["fingerprint"],
                "created_at": row["created_at"],
            })
        return result

    def delete_snapshot(self, snapshot_id: str) -> dict | None:
        """Delete a snapshot. Returns counts or None if not found."""
        snap = self.get_snapshot(snapshot_id)
        if snap is None:
            return None
        row_count = snap["row_count"]
        # FK cascade handles snapshot_rows
        self.conn.execute(
            "DELETE FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)
        )
        self.conn.commit()
        return {"deleted": snapshot_id, "rows_removed": row_count}

    def get_snapshot_row_map(self, snapshot_id: str) -> dict[str, str]:
        """Return {row_id: row_hash} for a snapshot."""
        cursor = self.conn.execute(
            "SELECT row_id, row_hash FROM snapshot_rows WHERE snapshot_id = ?",
            (snapshot_id,),
        )
        return {r["row_id"]: r["row_hash"] for r in cursor}

    def fetch_snapshot_rows(
        self, snapshot_id: str, row_ids: set[str] | None = None
    ) -> dict[str, dict]:
        """Return {row_id: decompressed_dict} from snapshot_rows."""
        if row_ids is not None:
            if not row_ids:
                return {}
            placeholders = ",".join("?" for _ in row_ids)
            sql = (
                f"SELECT row_id, row_json FROM snapshot_rows "
                f"WHERE snapshot_id = ? AND row_id IN ({placeholders})"
            )
            params: list[Any] = [snapshot_id] + list(row_ids)
        else:
            sql = "SELECT row_id, row_json FROM snapshot_rows WHERE snapshot_id = ?"
            params = [snapshot_id]
        cursor = self.conn.execute(sql, params)
        return {r["row_id"]: decompress_row(bytes(r["row_json"])) for r in cursor}

    def update_row(self, dataset_id: str, row_id: str, row_data: dict) -> None:
        """Update a single row in-place (for test mutation scenarios)."""
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE rows SET row_json = ?, row_hash = ?, updated_at = ? "
            "WHERE dataset_id = ? AND row_id = ?",
            (compress_row(row_data), row_hash(row_data), now, dataset_id, row_id),
        )
        self.conn.commit()

    def delete_row(self, dataset_id: str, row_id: str) -> None:
        """Delete a single row (for test mutation scenarios)."""
        self.conn.execute(
            "DELETE FROM rows WHERE dataset_id = ? AND row_id = ?",
            (dataset_id, row_id),
        )
        self.conn.commit()

    def insert_row(self, dataset_id: str, row_id: str, row_data: dict) -> None:
        """Insert a single row (for test mutation scenarios)."""
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "INSERT OR REPLACE INTO rows (dataset_id, row_id, row_json, row_hash, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (dataset_id, row_id, compress_row(row_data), row_hash(row_data), now),
        )
        self.conn.commit()

    # ------------------------------------------------------------------
    # Ingest
    # ------------------------------------------------------------------

    def ingest_dataset(
        self,
        dataset_id: str,
        rows_data: list[dict],
        primary_key: str,
        meta: dict,
        schema: list[dict],
        fts_fields: list[str] | None = None,
    ) -> tuple[int, list[str]]:
        """Insert a dataset and its rows with chunked transactions.

        Returns (row_count_committed, warnings).
        """
        now = datetime.now(timezone.utc).isoformat()
        fts_fields = fts_fields or []
        warnings: list[str] = []

        self.conn.execute(
            "INSERT INTO datasets (dataset_id, created_at, meta_json, schema_json, primary_key, fts_fields_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (dataset_id, now, json.dumps(meta), json.dumps(schema), primary_key, json.dumps(fts_fields)),
        )
        self.conn.commit()

        committed = 0
        for chunk_start in range(0, len(rows_data), INGEST_CHUNK_SIZE):
            chunk = rows_data[chunk_start : chunk_start + INGEST_CHUNK_SIZE]
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                for i, row in enumerate(chunk):
                    idx = chunk_start + i
                    if primary_key != "_row_id" and primary_key in row:
                        rid = str(row[primary_key])
                    else:
                        rid = f"r_{idx:08d}"
                    self.conn.execute(
                        "INSERT OR REPLACE INTO rows (dataset_id, row_id, row_json, row_hash, updated_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (dataset_id, rid, compress_row(row), row_hash(row), now),
                    )
                    if fts_fields:
                        text_parts = [str(row.get(f, "")) for f in fts_fields if row.get(f) is not None]
                        fts_text = " ".join(text_parts)
                        if fts_text.strip():
                            self.conn.execute(
                                "INSERT INTO fts_rows (dataset_id, row_id, text) VALUES (?, ?, ?)",
                                (dataset_id, rid, fts_text),
                            )
                self.conn.execute("COMMIT")
                committed += len(chunk)
            except Exception as e:
                self.conn.execute("ROLLBACK")
                warnings.append(f"chunk at offset {chunk_start} failed: {e}")
                break

        return committed, warnings

    # ------------------------------------------------------------------
    # Seeding (for tests — convenience wrapper around ingest_dataset)
    # ------------------------------------------------------------------

    def seed_dataset(
        self,
        rows_data: list[dict],
        dataset_id: str | None = None,
        primary_key: str | None = None,
        meta: dict | None = None,
        fts_fields: list[str] | None = None,
    ) -> str:
        """Insert a dataset + rows directly. Returns dataset_id."""
        dataset_id = dataset_id or generate_id("ds_")
        pk = primary_key or "_row_id"
        schema = infer_schema(rows_data)
        self.ingest_dataset(
            dataset_id=dataset_id,
            rows_data=rows_data,
            primary_key=pk,
            meta=meta or {},
            schema=schema,
            fts_fields=fts_fields,
        )
        return dataset_id
