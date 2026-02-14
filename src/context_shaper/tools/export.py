"""Export tool — re-format data from any source into TSV/YAML/Markdown."""

from __future__ import annotations

import json
import logging
from typing import Any

from .. import cursor as cur
from ..budget import _sanitize_cell, apply_transform, compile_tsv, parse_select_expr
from ..schemas import (
    BAD_CURSOR,
    BAD_REQUEST,
    INTERNAL,
    NOT_FOUND,
    Budget,
    error,
    success,
)
from ..storage import Storage, decompress_row

logger = logging.getLogger("context_shaper")

# Default budget for export is slightly larger per spec
_EXPORT_DEFAULT_MAX_CHARS = 16_000
_EXPORT_DEFAULT_RESERVE = 800


def handle_export(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    """Handle an export tool call. Returns the envelope dict."""
    try:
        return _handle_export_inner(args, storage)
    except Exception:
        logger.exception("export tool error")
        return error(INTERNAL, "unexpected error")


def _handle_export_inner(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    cursor_str = args.get("cursor")

    if cursor_str:
        try:
            payload = cur.decode(cursor_str)
        except cur.CursorError:
            return error(BAD_CURSOR, "invalid or tampered cursor")

        source = payload.get("source", {})
        format_spec = payload.get("format", {"type": "tsv", "style": "plain"})
        budget = Budget.from_dict(payload.get("budget"))
        offset = payload.get("offset", 0)
    else:
        source = args.get("source")
        if not source or not isinstance(source, dict):
            return error(BAD_REQUEST, "source is required")

        format_spec = args.get("format", {"type": "tsv", "style": "plain"})
        budget_raw = args.get("budget")
        if budget_raw:
            budget = Budget.from_dict(budget_raw)
        else:
            budget = Budget(
                max_chars=_EXPORT_DEFAULT_MAX_CHARS,
                reserve_chars=_EXPORT_DEFAULT_RESERVE,
            )
        offset = 0

    source_type = source.get("type")
    source_id = source.get("id")

    if source_type not in ("dataset", "view", "snapshot", "diff"):
        return error(BAD_REQUEST, f"unsupported source type: {source_type}")
    if not source_id:
        return error(BAD_REQUEST, "source.id is required")

    # Resolve rows + schema from source
    rows, schema, title = _resolve_source(storage, source_type, source_id, source)
    if rows is None:
        return error(NOT_FOUND, f"{source_type} not found: {source_id}")

    # Build columns from schema
    columns = [
        {"field": f["name"], "alias": f["name"], "transform": None, "transform_arg": None}
        for f in schema
    ]

    fmt_type = format_spec.get("type", "tsv") if isinstance(format_spec, dict) else "tsv"
    style = format_spec.get("style", "plain") if isinstance(format_spec, dict) else "plain"

    if fmt_type not in ("tsv", "yaml", "markdown"):
        return error(BAD_REQUEST, f"unsupported export format: {fmt_type}")

    # Paginate from offset
    remaining = rows[offset:]

    if fmt_type == "tsv":
        content, rows_returned = compile_tsv(remaining, columns, budget, include_header=True)
        content_type = "text/tab-separated-values"
    elif fmt_type == "yaml":
        content, rows_returned = _compile_yaml(remaining, columns, budget)
        content_type = "text/yaml"
    elif fmt_type == "markdown":
        content, rows_returned = _compile_markdown(
            remaining, columns, budget, title=title, style=style,
            total_rows=len(rows),
        )
        content_type = "text/markdown"
    else:
        return error(BAD_REQUEST, f"unsupported export format: {fmt_type}")

    # Cursor for next page
    new_offset = offset + rows_returned
    has_more = new_offset < len(rows)
    next_cursor = None
    next_suggested_call = None
    if has_more:
        cursor_payload = {
            "source": source,
            "format": format_spec,
            "budget": budget.to_dict(),
            "offset": new_offset,
        }
        next_cursor = cur.encode(cursor_payload)
        next_suggested_call = {
            "tool": "export",
            "args": {"cursor": next_cursor},
        }

    return success({
        "content_type": content_type,
        "content": content,
        "row_count_returned": rows_returned,
        "estimated_chars": len(content),
        "next_cursor": next_cursor,
        "next_suggested_call": next_suggested_call,
    })


# ---------------------------------------------------------------------------
# Source resolution
# ---------------------------------------------------------------------------

def _resolve_source(
    storage: Storage, source_type: str, source_id: str, source: dict
) -> tuple[list[dict] | None, list[dict], str]:
    """Resolve rows, schema, and title from a source descriptor.

    Returns (rows, schema, title). rows is None if source not found.
    """
    if source_type == "dataset":
        if not storage.dataset_exists(source_id):
            return None, [], ""
        ds = storage.get_dataset(source_id)
        schema = ds["schema"] if ds else []
        title = ds.get("title") or source_id if ds else source_id
        rows = storage.fetch_rows(source_id)
        return rows, schema, title

    if source_type == "view":
        view = storage.get_view(source_id)
        if view is None:
            return None, [], ""
        dataset_id = view["dataset_id"]
        query = json.loads(view["query_json"])
        schema = storage.get_dataset_schema(dataset_id)
        # Replay select if stored
        sel = query.get("select")
        if sel:
            schema_fields = {f["name"] for f in schema}
            columns = [parse_select_expr(expr, schema_fields) for expr in sel]
            # Reconstruct schema from select columns
            schema = [{"name": col["alias"], "type": "string"} for col in columns]
        title = f"View {source_id}"
        rows = storage.fetch_rows(dataset_id)
        # Apply select projection to rows
        if sel:
            schema_fields = {f["name"] for f in storage.get_dataset_schema(dataset_id)}
            proj_columns = [parse_select_expr(expr, schema_fields) for expr in sel]
            projected = []
            for row in rows:
                p = {}
                for col in proj_columns:
                    val = row.get(col["field"])
                    val = apply_transform(val, col["transform"], col["transform_arg"])
                    p[col["alias"]] = val
                projected.append(p)
            rows = projected
        return rows, schema, title

    if source_type == "snapshot":
        snap = storage.get_snapshot(source_id)
        if snap is None:
            return None, [], ""
        dataset_id = snap["dataset_id"]
        schema = storage.get_dataset_schema(dataset_id)
        title = f"Snapshot {source_id}"
        row_map = storage.fetch_snapshot_rows(source_id)
        # Return rows sorted by row_id
        rows = [row_map[rid] for rid in sorted(row_map.keys())]
        return rows, schema, title

    if source_type == "diff":
        # Diff source expects source.a and source.b snapshot IDs
        snap_a_id = source.get("a")
        snap_b_id = source.get("b")
        if not snap_a_id or not snap_b_id:
            return None, [], ""
        if not storage.snapshot_exists(snap_a_id) or not storage.snapshot_exists(snap_b_id):
            return None, [], ""

        # Compute diff rows (reuse logic from snapshots tool)
        map_a = storage.get_snapshot_row_map(snap_a_id)
        map_b = storage.get_snapshot_row_map(snap_b_id)
        ids_a = set(map_a.keys())
        ids_b = set(map_b.keys())
        added_ids = ids_b - ids_a
        deleted_ids = ids_a - ids_b
        common_ids = ids_a & ids_b
        modified_ids = {rid for rid in common_ids if map_a[rid] != map_b[rid]}

        # Get schema from b's dataset
        snap_b_meta = storage.get_snapshot(snap_b_id)
        dataset_id = snap_b_meta["dataset_id"] if snap_b_meta else ""
        schema = storage.get_dataset_schema(dataset_id) if dataset_id else []
        field_names = [f["name"] for f in schema]

        # Build diff rows
        diff_rows: list[dict] = []

        # MOD
        if modified_ids:
            rows_a = storage.fetch_snapshot_rows(snap_a_id, modified_ids)
            rows_b = storage.fetch_snapshot_rows(snap_b_id, modified_ids)
            for rid in sorted(modified_ids):
                a_data = rows_a.get(rid, {})
                b_data = rows_b.get(rid, {})
                changed = sorted(k for k in set(a_data) | set(b_data) if a_data.get(k) != b_data.get(k))
                row = {"op": "MOD", "id": rid, "changed_fields": ",".join(changed)}
                for fn in field_names:
                    row[fn] = b_data.get(fn)
                diff_rows.append(row)

        # ADD
        if added_ids:
            rows_b = storage.fetch_snapshot_rows(snap_b_id, added_ids)
            for rid in sorted(added_ids):
                b_data = rows_b.get(rid, {})
                row = {"op": "ADD", "id": rid, "changed_fields": ""}
                for fn in field_names:
                    row[fn] = b_data.get(fn)
                diff_rows.append(row)

        # DEL
        if deleted_ids:
            rows_a = storage.fetch_snapshot_rows(snap_a_id, deleted_ids)
            for rid in sorted(deleted_ids):
                a_data = rows_a.get(rid, {})
                row = {"op": "DEL", "id": rid, "changed_fields": ""}
                for fn in field_names:
                    row[fn] = a_data.get(fn)
                diff_rows.append(row)

        diff_schema = [
            {"name": "op", "type": "string"},
            {"name": "id", "type": "string"},
            {"name": "changed_fields", "type": "string"},
        ] + schema
        title = f"Diff {snap_a_id} vs {snap_b_id}"
        return diff_rows, diff_schema, title

    return None, [], ""


# ---------------------------------------------------------------------------
# YAML compiler
# ---------------------------------------------------------------------------

def _compile_yaml(
    rows: list[dict], columns: list[dict], budget: Budget
) -> tuple[str, int]:
    """Compile rows into budget-bounded YAML."""
    effective = budget.effective_chars
    max_rows = budget.max_rows
    parts: list[str] = []
    char_count = 0
    row_count = 0

    for row in rows:
        if row_count >= max_rows:
            break
        entry_lines = []
        entry_lines.append("- ")
        first = True
        for col in columns:
            val = row.get(col["field"])
            val = apply_transform(val, col["transform"], col["transform_arg"])
            safe = _yaml_safe_value(val)
            if first:
                entry_lines[-1] += f"{col['alias']}: {safe}\n"
                first = False
            else:
                entry_lines.append(f"  {col['alias']}: {safe}\n")
        entry = "".join(entry_lines)
        if char_count + len(entry) > effective:
            break
        parts.append(entry)
        char_count += len(entry)
        row_count += 1

    return "".join(parts), row_count


def _yaml_safe_value(val: Any) -> str:
    """Convert a value to a YAML-safe string representation."""
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    s = str(val)
    # Quote if it contains special chars or looks like a number/bool
    if any(c in s for c in ":#{}[]|>&*!%@`\n\t") or s.lower() in ("true", "false", "null", "yes", "no"):
        return json.dumps(s)
    return json.dumps(s)


# ---------------------------------------------------------------------------
# Markdown compiler
# ---------------------------------------------------------------------------

def _compile_markdown(
    rows: list[dict],
    columns: list[dict],
    budget: Budget,
    title: str = "",
    style: str = "plain",
    total_rows: int = 0,
) -> tuple[str, int]:
    """Compile rows into budget-bounded Markdown table."""
    effective = budget.effective_chars
    max_rows = budget.max_rows
    parts: list[str] = []
    char_count = 0

    # Header metadata for report_table style
    if style == "report_table" and title:
        header_meta = f"## {_md_safe_title(title)}\n\n"
        if len(header_meta) > effective:
            return header_meta[:effective], 0
        parts.append(header_meta)
        char_count += len(header_meta)

    # Table header
    col_names = [col["alias"] for col in columns]
    header_line = "| " + " | ".join(col_names) + " |\n"
    separator = "| " + " | ".join("---" for _ in col_names) + " |\n"
    table_header = header_line + separator

    if char_count + len(table_header) > effective:
        return "".join(parts) + table_header[:effective - char_count], 0
    parts.append(table_header)
    char_count += len(table_header)

    # Data rows
    row_count = 0
    for row in rows:
        if row_count >= max_rows:
            break
        cells = []
        for col in columns:
            val = row.get(col["field"])
            val = apply_transform(val, col["transform"], col["transform_arg"])
            cells.append(_md_safe_cell(val))
        line = "| " + " | ".join(cells) + " |\n"
        if char_count + len(line) > effective:
            break
        parts.append(line)
        char_count += len(line)
        row_count += 1

    # Footer for report_table
    if style == "report_table":
        footer = f"\n*{row_count} of {total_rows} rows, {len(columns)} columns*\n"
        if char_count + len(footer) <= effective:
            parts.append(footer)
            char_count += len(footer)

    return "".join(parts), row_count


def _md_safe_cell(val: Any) -> str:
    """Make a value safe for Markdown table cell."""
    if val is None:
        return ""
    s = str(val)
    s = s.replace("|", "\\|").replace("\n", " ").replace("\r", "")
    return s


def _md_safe_title(val: str) -> str:
    """Sanitize a title for use in Markdown heading (prevent injection)."""
    # Strip characters that could create links, images, or HTML
    s = val.replace("\n", " ").replace("\r", "").replace("<", "").replace(">", "")
    s = s.replace("[", "").replace("]", "").replace("(", "").replace(")", "")
    # Truncate to reasonable length
    if len(s) > 200:
        s = s[:200] + "..."
    return s
