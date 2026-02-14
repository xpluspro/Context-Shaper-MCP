"""Datasets tool — ingest, list, get, stats, delete."""

from __future__ import annotations

import base64
import csv
import gzip
import io
import json
import logging
import re
import time
import uuid
from typing import Any

from ..schemas import (
    BAD_REQUEST,
    INTERNAL,
    NOT_FOUND,
    TOO_LARGE,
    error,
    success,
)
from ..storage import Storage, generate_id, infer_schema

logger = logging.getLogger("context_shaper")

DEFAULT_MAX_BYTES = 5 * 1024 * 1024  # 5 MB
DEFAULT_MAX_INGEST_ROWS = 100_000

# Key normalization: lowercase, replace non-alnum with underscore, collapse
_KEY_NORM_RE = re.compile(r"[^a-z0-9]+")


def _normalize_key(key: str) -> str:
    return _KEY_NORM_RE.sub("_", key.lower()).strip("_")


# ---------------------------------------------------------------------------
# Payload decoding
# ---------------------------------------------------------------------------

def _decode_payload(data: str, encoding: str) -> str:
    """Decode the raw string payload according to content_encoding."""
    if encoding == "identity" or not encoding:
        return data
    if encoding == "base64":
        return base64.b64decode(data).decode("utf-8")
    if encoding == "gzip":
        raw = base64.b64decode(data)
        return gzip.decompress(raw).decode("utf-8")
    raise ValueError(f"unsupported content_encoding: {encoding}")


# ---------------------------------------------------------------------------
# Format parsers — all return list[dict]
# ---------------------------------------------------------------------------

def _parse_jsonl(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def _parse_json(text: str) -> list[dict]:
    data = json.loads(text)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return [data]
    raise ValueError("JSON input must be an array or object")


def _parse_csv_text(text: str, delimiter: str = ",") -> list[dict]:
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    rows = []
    for row in reader:
        # csv.DictReader returns all values as strings; try numeric coercion
        coerced: dict[str, Any] = {}
        for k, v in row.items():
            if k is None:
                continue
            if v is None or v == "":
                coerced[k] = None
            else:
                coerced[k] = _coerce_value(v)
        rows.append(coerced)
    return rows


def _parse_text(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines():
        if line:
            rows.append({"line": line})
    return rows


def _coerce_value(v: str) -> Any:
    """Try to coerce a string to number or bool."""
    if v.lower() == "true":
        return True
    if v.lower() == "false":
        return False
    try:
        if "." in v:
            return float(v)
        return int(v)
    except ValueError:
        return v


# ---------------------------------------------------------------------------
# Main handler
# ---------------------------------------------------------------------------

def handle_datasets(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    action = args.get("action")
    if action not in ("ingest", "list", "get", "stats", "delete"):
        return error(BAD_REQUEST, f"unknown action: {action}")

    try:
        if action == "ingest":
            return _handle_ingest(args, storage)
        if action == "list":
            return _handle_list(storage)
        if action == "get":
            return _handle_get(args, storage)
        if action == "stats":
            return _handle_stats(args, storage)
        if action == "delete":
            return _handle_delete(args, storage)
    except Exception as e:
        logger.exception("datasets.%s error", action)
        return error(INTERNAL, "unexpected error")

    return error(BAD_REQUEST, f"unknown action: {action}")


# ---------------------------------------------------------------------------
# Ingest
# ---------------------------------------------------------------------------

def _handle_ingest(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    inp = args.get("input")
    if not inp or not isinstance(inp, dict):
        return error(BAD_REQUEST, "input is required for ingest")

    data_str = inp.get("data")
    if not isinstance(data_str, str):
        return error(BAD_REQUEST, "input.data must be a string")

    fmt = inp.get("type", "jsonl")
    encoding = inp.get("content_encoding", "identity")

    options = args.get("options") or {}
    max_bytes = options.get("max_bytes", DEFAULT_MAX_BYTES)

    # Size check on raw payload
    if len(data_str.encode("utf-8")) > max_bytes:
        return error(TOO_LARGE, f"payload exceeds max_bytes ({max_bytes})")

    # Decode
    try:
        text = _decode_payload(data_str, encoding)
    except Exception as e:
        return error(BAD_REQUEST, f"failed to decode payload: {e}")

    # Size check on decoded payload
    if len(text.encode("utf-8")) > max_bytes:
        return error(TOO_LARGE, f"decoded payload exceeds max_bytes ({max_bytes})")

    # Parse
    try:
        if fmt == "jsonl":
            rows = _parse_jsonl(text)
        elif fmt == "json":
            rows = _parse_json(text)
        elif fmt == "csv":
            rows = _parse_csv_text(text, delimiter=",")
        elif fmt == "tsv":
            rows = _parse_csv_text(text, delimiter="\t")
        elif fmt == "text":
            rows = _parse_text(text)
        else:
            return error(BAD_REQUEST, f"unsupported input type: {fmt}")
    except Exception as e:
        return error(BAD_REQUEST, f"failed to parse {fmt}: {e}")

    if not rows:
        return error(BAD_REQUEST, "input contains no rows")

    # Row count cap
    max_rows = options.get("max_rows", DEFAULT_MAX_INGEST_ROWS)
    if len(rows) > max_rows:
        return error(TOO_LARGE, f"row count {len(rows)} exceeds max_rows ({max_rows})")

    # Normalize keys
    if options.get("normalize_keys", True):
        rows = [{_normalize_key(k): v for k, v in row.items()} for row in rows]

    # Schema inference
    schema = infer_schema(rows)

    # Primary key
    pk = options.get("primary_key", "_row_id")
    if pk != "_row_id":
        field_names = {s["name"] for s in schema}
        if pk not in field_names:
            return error(BAD_REQUEST, f"primary_key '{pk}' not found in data fields")

    # Meta
    meta = args.get("meta") or {}

    # FTS fields
    fts_fields = options.get("fts_fields") or []

    # Generate dataset ID and ingest
    dataset_id = generate_id("ds_")
    row_count, warnings = storage.ingest_dataset(
        dataset_id=dataset_id,
        rows_data=rows,
        primary_key=pk,
        meta=meta,
        schema=schema,
        fts_fields=fts_fields,
    )

    # Build suggested next call
    select_fields = [s["name"] for s in schema[:3]]  # first 3 fields
    next_suggested_call = {
        "tool": "view",
        "args": {
            "dataset_id": dataset_id,
            "select": select_fields,
            "budget": {"max_chars": 8000},
        },
    }

    return success({
        "dataset_id": dataset_id,
        "row_count": row_count,
        "schema": schema,
        "warnings": warnings,
        "next_suggested_call": next_suggested_call,
    })


# ---------------------------------------------------------------------------
# List / Get / Stats / Delete
# ---------------------------------------------------------------------------

def _handle_list(storage: Storage) -> dict[str, Any]:
    return success({"datasets": storage.list_datasets()})


def _handle_get(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    dataset_id = args.get("dataset_id")
    if not dataset_id:
        return error(BAD_REQUEST, "dataset_id is required")

    ds = storage.get_dataset(dataset_id)
    if ds is None:
        return error(NOT_FOUND, f"dataset not found: {dataset_id}")

    return success(ds)


def _handle_stats(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    dataset_id = args.get("dataset_id")
    if not dataset_id:
        return error(BAD_REQUEST, "dataset_id is required")

    stats = storage.dataset_stats(dataset_id)
    if stats is None:
        return error(NOT_FOUND, f"dataset not found: {dataset_id}")

    return success(stats)


def _handle_delete(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    dataset_id = args.get("dataset_id")
    if not dataset_id:
        return error(BAD_REQUEST, "dataset_id is required")

    result = storage.delete_dataset(dataset_id)
    if result is None:
        return error(NOT_FOUND, f"dataset not found: {dataset_id}")

    return success(result)
