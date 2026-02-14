"""Snapshots tool — create, list, get, delete, diff with ADD|DEL|MOD."""

from __future__ import annotations

import logging
from typing import Any

from .. import cursor as cur
from ..budget import compile_tsv, parse_select_expr
from ..schemas import (
    BAD_CURSOR,
    BAD_REQUEST,
    INTERNAL,
    NOT_FOUND,
    Budget,
    error,
    success,
)
from ..storage import Storage

logger = logging.getLogger("context_shaper")


def handle_snapshots(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    """Handle a snapshots tool call. Returns the envelope dict."""
    action = args.get("action")
    if action not in ("create", "diff", "get", "list", "delete"):
        return error(BAD_REQUEST, f"unknown action: {action}")

    try:
        if action == "create":
            return _handle_create(args, storage)
        if action == "diff":
            return _handle_diff(args, storage)
        if action == "get":
            return _handle_get(args, storage)
        if action == "list":
            return _handle_list(args, storage)
        if action == "delete":
            return _handle_delete(args, storage)
    except Exception:
        logger.exception("snapshots.%s error", action)
        return error(INTERNAL, "unexpected error")

    return error(BAD_REQUEST, f"unknown action: {action}")


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------

def _handle_create(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    dataset_id = args.get("dataset_id")
    if not dataset_id:
        return error(BAD_REQUEST, "dataset_id is required for create")

    if not storage.dataset_exists(dataset_id):
        return error(NOT_FOUND, f"dataset not found: {dataset_id}")

    snap = storage.create_snapshot(dataset_id)

    return success({
        **snap,
        "next_suggested_call": {
            "tool": "snapshots",
            "args": {"action": "list", "dataset_id": dataset_id},
        },
    })


# ---------------------------------------------------------------------------
# Diff
# ---------------------------------------------------------------------------

def _handle_diff(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    cursor_str = args.get("cursor")

    if cursor_str:
        # Cursor path — decode and use canonical query
        try:
            payload = cur.decode(cursor_str)
        except cur.CursorError:
            return error(BAD_CURSOR, "invalid or tampered cursor")

        snap_a = payload.get("a")
        snap_b = payload.get("b")
        select_raw = payload.get("select")
        format_spec = payload.get("format", {"type": "tsv", "header": True})
        budget = Budget.from_dict(payload.get("budget"))
        offset = payload.get("offset", 0)
    else:
        # Fresh query path
        snap_a = args.get("a")
        snap_b = args.get("b")
        if not snap_a or not snap_b:
            return error(BAD_REQUEST, "both 'a' and 'b' snapshot IDs required for diff")

        select_raw = args.get("select")
        format_spec = args.get("format", {"type": "tsv", "header": True})
        budget = Budget.from_dict(args.get("budget"))
        offset = 0

    # Validate snapshots exist
    if not storage.snapshot_exists(snap_a):
        return error(NOT_FOUND, f"snapshot not found: {snap_a}")
    if not storage.snapshot_exists(snap_b):
        return error(NOT_FOUND, f"snapshot not found: {snap_b}")

    # Get snapshot row maps {row_id: row_hash}
    map_a = storage.get_snapshot_row_map(snap_a)
    map_b = storage.get_snapshot_row_map(snap_b)

    ids_a = set(map_a.keys())
    ids_b = set(map_b.keys())

    added_ids = ids_b - ids_a
    deleted_ids = ids_a - ids_b
    common_ids = ids_a & ids_b
    modified_ids = {rid for rid in common_ids if map_a[rid] != map_b[rid]}

    # For MOD rows, compute changed_fields by comparing actual row data
    mod_changed: dict[str, str] = {}
    if modified_ids:
        rows_a = storage.fetch_snapshot_rows(snap_a, modified_ids)
        rows_b = storage.fetch_snapshot_rows(snap_b, modified_ids)
        for rid in modified_ids:
            a_data = rows_a.get(rid, {})
            b_data = rows_b.get(rid, {})
            changed = _compute_changed_fields(a_data, b_data)
            mod_changed[rid] = ",".join(changed)

    # Get schema from snapshot b's dataset for select validation
    snap_b_meta = storage.get_snapshot(snap_b)
    dataset_id = snap_b_meta["dataset_id"] if snap_b_meta else ""
    schema = storage.get_dataset_schema(dataset_id) if dataset_id else []
    schema_fields = {f["name"] for f in schema}

    # Parse select columns (projected columns after the 3 fixed columns)
    if select_raw:
        columns = [parse_select_expr(expr, schema_fields) for expr in select_raw]
    else:
        columns = [
            {"field": f["name"], "alias": f["name"], "transform": None, "transform_arg": None}
            for f in schema
        ]

    # Build diff rows in deterministic order: MOD, ADD, DEL — each sorted by row_id
    diff_rows = _build_diff_rows(
        storage, snap_a, snap_b,
        modified_ids, added_ids, deleted_ids,
        mod_changed, columns,
    )

    # Paginate from offset
    remaining = diff_rows[offset:]

    # Build TSV columns: fixed (op, id, changed_fields) + projected columns
    tsv_columns = [
        {"field": "op", "alias": "op", "transform": None, "transform_arg": None},
        {"field": "id", "alias": "id", "transform": None, "transform_arg": None},
        {"field": "changed_fields", "alias": "changed_fields", "transform": None, "transform_arg": None},
    ] + columns

    include_header = format_spec.get("header", True) if isinstance(format_spec, dict) else True
    content, rows_returned = compile_tsv(remaining, tsv_columns, budget, include_header=include_header)

    # Cursor for next page
    new_offset = offset + rows_returned
    has_more = new_offset < len(diff_rows)
    next_cursor = None
    next_suggested_call = None
    if has_more:
        cursor_payload = {
            "a": snap_a,
            "b": snap_b,
            "select": select_raw,
            "format": format_spec,
            "budget": budget.to_dict(),
            "offset": new_offset,
        }
        next_cursor = cur.encode(cursor_payload)
        next_suggested_call = {
            "tool": "snapshots",
            "args": {"action": "diff", "cursor": next_cursor},
        }

    return success({
        "content_type": "text/tab-separated-values",
        "content": content,
        "row_count_returned": rows_returned,
        "estimated_chars": len(content),
        "next_cursor": next_cursor,
        "next_suggested_call": next_suggested_call,
    })


def _compute_changed_fields(a_data: dict, b_data: dict) -> list[str]:
    """Compare two row dicts and return alphabetically sorted changed field names."""
    all_keys = set(a_data.keys()) | set(b_data.keys())
    changed = []
    for key in all_keys:
        val_a = a_data.get(key)
        val_b = b_data.get(key)
        if val_a != val_b:
            changed.append(key)
    changed.sort()
    return changed


def _build_diff_rows(
    storage: Storage,
    snap_a: str,
    snap_b: str,
    modified_ids: set[str],
    added_ids: set[str],
    deleted_ids: set[str],
    mod_changed: dict[str, str],
    columns: list[dict],
) -> list[dict]:
    """Build flat diff row dicts with op/id/changed_fields + projected fields.

    Order: MOD (sorted by id), ADD (sorted by id), DEL (sorted by id).
    """
    diff_rows: list[dict] = []

    # MOD rows — values from snapshot b
    if modified_ids:
        rows_b = storage.fetch_snapshot_rows(snap_b, modified_ids)
        for rid in sorted(modified_ids):
            row_data = rows_b.get(rid, {})
            diff_row = {
                "op": "MOD",
                "id": rid,
                "changed_fields": mod_changed.get(rid, ""),
            }
            for col in columns:
                diff_row[col["field"]] = row_data.get(col["field"])
            diff_rows.append(diff_row)

    # ADD rows — values from snapshot b
    if added_ids:
        rows_b = storage.fetch_snapshot_rows(snap_b, added_ids)
        for rid in sorted(added_ids):
            row_data = rows_b.get(rid, {})
            diff_row = {
                "op": "ADD",
                "id": rid,
                "changed_fields": "",
            }
            for col in columns:
                diff_row[col["field"]] = row_data.get(col["field"])
            diff_rows.append(diff_row)

    # DEL rows — values from snapshot a
    if deleted_ids:
        rows_a = storage.fetch_snapshot_rows(snap_a, deleted_ids)
        for rid in sorted(deleted_ids):
            row_data = rows_a.get(rid, {})
            diff_row = {
                "op": "DEL",
                "id": rid,
                "changed_fields": "",
            }
            for col in columns:
                diff_row[col["field"]] = row_data.get(col["field"])
            diff_rows.append(diff_row)

    return diff_rows


# ---------------------------------------------------------------------------
# Get / List / Delete
# ---------------------------------------------------------------------------

def _handle_get(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    snapshot_id = args.get("snapshot_id")
    if not snapshot_id:
        return error(BAD_REQUEST, "snapshot_id is required")

    snap = storage.get_snapshot(snapshot_id)
    if snap is None:
        return error(NOT_FOUND, f"snapshot not found: {snapshot_id}")

    return success(snap)


def _handle_list(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    dataset_id = args.get("dataset_id")
    if not dataset_id:
        return error(BAD_REQUEST, "dataset_id is required for list")

    if not storage.dataset_exists(dataset_id):
        return error(NOT_FOUND, f"dataset not found: {dataset_id}")

    return success({"snapshots": storage.list_snapshots(dataset_id)})


def _handle_delete(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    snapshot_id = args.get("snapshot_id")
    if not snapshot_id:
        return error(BAD_REQUEST, "snapshot_id is required")

    result = storage.delete_snapshot(snapshot_id)
    if result is None:
        return error(NOT_FOUND, f"snapshot not found: {snapshot_id}")

    return success(result)
