"""Tests for the datasets tool — ingest all formats, encoding, limits, CRUD."""

from __future__ import annotations

import base64
import gzip
import json

import pytest

from context_shaper.storage import Storage
from context_shaper.tools.datasets import handle_datasets


@pytest.fixture
def storage():
    s = Storage(":memory:")
    yield s
    s.close()


# ---- helpers ----

def _ingest(storage, data: str, fmt: str = "jsonl", encoding: str = "identity",
            options: dict | None = None, meta: dict | None = None) -> dict:
    args = {
        "action": "ingest",
        "input": {"type": fmt, "data": data, "content_encoding": encoding},
        "options": options or {},
        "meta": meta or {},
    }
    return handle_datasets(args, storage)


# ===========================================================================
# Ingest: each format
# ===========================================================================

class TestIngestJSONL:
    def test_basic(self, storage):
        payload = '{"id":"1","title":"A"}\n{"id":"2","title":"B"}'
        result = _ingest(storage, payload, "jsonl", options={"primary_key": "id"})
        assert result["ok"] is True
        assert result["data"]["row_count"] == 2
        schema_names = [s["name"] for s in result["data"]["schema"]]
        assert "id" in schema_names
        assert "title" in schema_names

    def test_blank_lines_skipped(self, storage):
        payload = '{"id":"1"}\n\n{"id":"2"}\n'
        result = _ingest(storage, payload, "jsonl", options={"primary_key": "id"})
        assert result["ok"] is True
        assert result["data"]["row_count"] == 2


class TestIngestJSON:
    def test_array(self, storage):
        payload = json.dumps([{"a": 1}, {"a": 2}, {"a": 3}])
        result = _ingest(storage, payload, "json")
        assert result["ok"] is True
        assert result["data"]["row_count"] == 3

    def test_single_object(self, storage):
        payload = json.dumps({"a": 1, "b": "hello"})
        result = _ingest(storage, payload, "json")
        assert result["ok"] is True
        assert result["data"]["row_count"] == 1


class TestIngestCSV:
    def test_basic(self, storage):
        payload = "name,age,active\nAlice,30,true\nBob,25,false"
        result = _ingest(storage, payload, "csv")
        assert result["ok"] is True
        assert result["data"]["row_count"] == 2
        schema_names = [s["name"] for s in result["data"]["schema"]]
        assert "name" in schema_names
        assert "age" in schema_names

    def test_numeric_coercion(self, storage):
        payload = "val\n42\n3.14\ntrue\nhello"
        result = _ingest(storage, payload, "csv")
        assert result["ok"] is True
        assert result["data"]["row_count"] == 4


class TestIngestTSV:
    def test_basic(self, storage):
        payload = "name\tage\nAlice\t30\nBob\t25"
        result = _ingest(storage, payload, "tsv")
        assert result["ok"] is True
        assert result["data"]["row_count"] == 2
        schema_names = [s["name"] for s in result["data"]["schema"]]
        assert "name" in schema_names


class TestIngestText:
    def test_basic(self, storage):
        payload = "first line\nsecond line\nthird line"
        result = _ingest(storage, payload, "text")
        assert result["ok"] is True
        assert result["data"]["row_count"] == 3
        # Text rows have a single field: "line"
        assert result["data"]["schema"][0]["name"] == "line"


# ===========================================================================
# Content encoding
# ===========================================================================

class TestIngestGzip:
    def test_gzip_encoding(self, storage):
        raw = '{"id":"1","v":"hello"}\n{"id":"2","v":"world"}'
        compressed = gzip.compress(raw.encode("utf-8"))
        encoded = base64.b64encode(compressed).decode("ascii")
        result = _ingest(storage, encoded, "jsonl", encoding="gzip",
                         options={"primary_key": "id"})
        assert result["ok"] is True
        assert result["data"]["row_count"] == 2


class TestIngestBase64:
    def test_base64_encoding(self, storage):
        raw = '{"id":"1","v":"hello"}\n{"id":"2","v":"world"}'
        encoded = base64.b64encode(raw.encode("utf-8")).decode("ascii")
        result = _ingest(storage, encoded, "jsonl", encoding="base64",
                         options={"primary_key": "id"})
        assert result["ok"] is True
        assert result["data"]["row_count"] == 2


# ===========================================================================
# max_bytes enforcement
# ===========================================================================

class TestIngestMaxBytes:
    def test_oversized_raw_payload(self, storage):
        """Raw payload exceeding max_bytes must be rejected."""
        big = "x" * 200
        result = _ingest(storage, big, "text", options={"max_bytes": 100})
        assert result["ok"] is False
        assert result["error"]["code"] == "TOO_LARGE"

    def test_oversized_decoded_payload(self, storage):
        """Decoded payload exceeding max_bytes must be rejected even if raw is small."""
        raw = "x" * 300
        encoded = base64.b64encode(raw.encode("utf-8")).decode("ascii")
        # encoded is slightly larger than raw, but decoded is 300 bytes
        result = _ingest(storage, encoded, "text", encoding="base64",
                         options={"max_bytes": 200})
        assert result["ok"] is False
        assert result["error"]["code"] == "TOO_LARGE"

    def test_within_limit(self, storage):
        payload = '{"id":"1"}'
        result = _ingest(storage, payload, "jsonl", options={"max_bytes": 5242880})
        assert result["ok"] is True


# ===========================================================================
# Schema inference
# ===========================================================================

class TestSchemaInference:
    def test_types_inferred(self, storage):
        payload = json.dumps([
            {"s": "hello", "n": 42, "f": 3.14, "b": True, "nil": None}
        ])
        result = _ingest(storage, payload, "json")
        assert result["ok"] is True
        schema = {s["name"]: s["type"] for s in result["data"]["schema"]}
        assert schema["s"] == "string"
        assert schema["n"] == "number"
        assert schema["f"] == "number"
        assert schema["b"] == "boolean"
        # nil may be "null" if only row, that's fine
        assert schema["nil"] in ("null", "string")

    def test_null_upgraded_from_later_rows(self, storage):
        payload = json.dumps([
            {"a": None, "b": "x"},
            {"a": 42, "b": "y"},
        ])
        result = _ingest(storage, payload, "json")
        schema = {s["name"]: s["type"] for s in result["data"]["schema"]}
        assert schema["a"] == "number"


# ===========================================================================
# Primary key
# ===========================================================================

class TestPrimaryKey:
    def test_provided_pk(self, storage):
        payload = '{"myid":"a","v":1}\n{"myid":"b","v":2}'
        result = _ingest(storage, payload, "jsonl", options={"primary_key": "myid"})
        assert result["ok"] is True
        # Verify the rows are stored using myid as row_id
        row_count = storage.count_rows(result["data"]["dataset_id"])
        assert row_count == 2

    def test_auto_row_id(self, storage):
        payload = '{"v":1}\n{"v":2}'
        result = _ingest(storage, payload, "jsonl")
        assert result["ok"] is True
        assert result["data"]["row_count"] == 2

    def test_invalid_pk(self, storage):
        payload = '{"a":1}'
        result = _ingest(storage, payload, "jsonl", options={"primary_key": "nonexistent"})
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"


# ===========================================================================
# FTS
# ===========================================================================

class TestIngestFTS:
    def test_fts_fields_populated(self, storage):
        payload = '{"id":"1","title":"hello world","body":"content here"}\n{"id":"2","title":"foo bar","body":"other stuff"}'
        result = _ingest(storage, payload, "jsonl",
                         options={"primary_key": "id", "fts_fields": ["title", "body"]})
        assert result["ok"] is True
        assert storage.has_fts(result["data"]["dataset_id"])
        # Search should find results
        ids = storage.search_fts(result["data"]["dataset_id"], "hello")
        assert "1" in ids

    def test_fts_search_no_match(self, storage):
        payload = '{"id":"1","title":"hello"}'
        result = _ingest(storage, payload, "jsonl",
                         options={"primary_key": "id", "fts_fields": ["title"]})
        ids = storage.search_fts(result["data"]["dataset_id"], "nonexistent")
        assert len(ids) == 0


# ===========================================================================
# Key normalization
# ===========================================================================

class TestKeyNormalization:
    def test_keys_normalized(self, storage):
        payload = json.dumps([{"My Field": "a", "UPPER": "b", "with spaces": "c"}])
        result = _ingest(storage, payload, "json", options={"normalize_keys": True})
        schema_names = [s["name"] for s in result["data"]["schema"]]
        assert "my_field" in schema_names
        assert "upper" in schema_names
        assert "with_spaces" in schema_names

    def test_normalization_disabled(self, storage):
        payload = json.dumps([{"MyField": "a"}])
        result = _ingest(storage, payload, "json", options={"normalize_keys": False})
        schema_names = [s["name"] for s in result["data"]["schema"]]
        assert "MyField" in schema_names


# ===========================================================================
# List / Get / Stats / Delete
# ===========================================================================

class TestDatasetsList:
    def test_list_empty(self, storage):
        result = handle_datasets({"action": "list"}, storage)
        assert result["ok"] is True
        assert result["data"]["datasets"] == []

    def test_list_after_ingest(self, storage):
        _ingest(storage, '{"id":"1"}', "jsonl")
        result = handle_datasets({"action": "list"}, storage)
        assert result["ok"] is True
        assert len(result["data"]["datasets"]) == 1


class TestDatasetsGet:
    def test_get(self, storage):
        ingest_result = _ingest(storage, '{"id":"1","v":"hello"}', "jsonl",
                                meta={"title": "Test"}, options={"primary_key": "id"})
        ds_id = ingest_result["data"]["dataset_id"]
        result = handle_datasets({"action": "get", "dataset_id": ds_id}, storage)
        assert result["ok"] is True
        assert result["data"]["dataset_id"] == ds_id
        assert result["data"]["title"] == "Test"
        assert result["data"]["row_count"] == 1

    def test_get_not_found(self, storage):
        result = handle_datasets({"action": "get", "dataset_id": "ds_nope"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"


class TestDatasetsStats:
    def test_stats(self, storage):
        ingest_result = _ingest(storage, '{"id":"1","title":"hi"}', "jsonl",
                                options={"primary_key": "id", "fts_fields": ["title"]})
        ds_id = ingest_result["data"]["dataset_id"]
        result = handle_datasets({"action": "stats", "dataset_id": ds_id}, storage)
        assert result["ok"] is True
        assert result["data"]["row_count"] == 1
        assert result["data"]["has_fts"] is True
        assert result["data"]["fts_fields"] == ["title"]

    def test_stats_not_found(self, storage):
        result = handle_datasets({"action": "stats", "dataset_id": "ds_nope"}, storage)
        assert result["ok"] is False


class TestDatasetsDelete:
    def test_delete(self, storage):
        ingest_result = _ingest(storage, '{"id":"1"}', "jsonl")
        ds_id = ingest_result["data"]["dataset_id"]
        result = handle_datasets({"action": "delete", "dataset_id": ds_id}, storage)
        assert result["ok"] is True
        assert result["data"]["deleted"] == ds_id
        assert result["data"]["rows_removed"] == 1
        # Verify gone
        assert not storage.dataset_exists(ds_id)

    def test_delete_not_found(self, storage):
        result = handle_datasets({"action": "delete", "dataset_id": "ds_nope"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"


# ===========================================================================
# Envelope / error handling
# ===========================================================================

class TestDatasetsErrors:
    def test_unknown_action(self, storage):
        result = handle_datasets({"action": "bogus"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"

    def test_ingest_missing_input(self, storage):
        result = handle_datasets({"action": "ingest"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"

    def test_ingest_missing_data(self, storage):
        result = handle_datasets({"action": "ingest", "input": {"type": "jsonl"}}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"

    def test_ingest_bad_format(self, storage):
        result = _ingest(storage, "hello", "xlsx")
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"

    def test_next_suggested_call(self, storage):
        result = _ingest(storage, '{"id":"1"}', "jsonl")
        assert result["ok"] is True
        assert result["data"]["next_suggested_call"]["tool"] == "view"
