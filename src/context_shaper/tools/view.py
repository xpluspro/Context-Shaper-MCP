"""View tool — budget-bounded, cursor-paginated TSV views."""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from typing import Any

from .. import cursor as cur
from ..budget import compile_tsv, parse_select_expr
from ..dsl import (
    DSLError,
    get_fts_terms,
    has_fts_predicates,
    matches_where,
    validate_and_compile_where,
    validate_order,
    validate_select,
)
from ..schemas import (
    BAD_CURSOR,
    BAD_DSL,
    BAD_REQUEST,
    INTERNAL,
    NOT_FOUND,
    Budget,
    error,
    success,
)
from ..storage import Storage, generate_id

logger = logging.getLogger("context_shaper")


def _query_hash(query_dict: dict) -> str:
    canonical = json.dumps(query_dict, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _sort_rows(rows: list[dict], order: list[dict] | None) -> list[dict]:
    if not order:
        return rows

    result = list(rows)
    for item in reversed(order):
        field = item["field"]
        desc = item.get("dir", "asc") == "desc"
        result.sort(
            key=lambda r, f=field: (r.get(f) is None, r.get(f) if r.get(f) is not None else ""),
            reverse=desc,
        )
    return result


def handle_view(args: dict[str, Any], storage: Storage) -> dict[str, Any]:
    """Handle a view tool call. Returns the envelope dict."""
    request_id = str(uuid.uuid4())[:8]

    try:
        return _handle_view_inner(args, storage, request_id)
    except Exception as e:
        logger.exception("view tool error request_id=%s", request_id)
        return error(INTERNAL, "unexpected error")


def _handle_view_inner(
    args: dict[str, Any], storage: Storage, request_id: str
) -> dict[str, Any]:
    dataset_id = args.get("dataset_id")
    cursor_str = args.get("cursor")

    # ---- Cursor path: decode and use canonical query ----
    if cursor_str:
        try:
            payload = cur.decode(cursor_str)
        except cur.CursorError:
            return error(BAD_CURSOR, "invalid or tampered cursor")

        dataset_id = payload.get("dataset_id")
        if not dataset_id:
            return error(BAD_CURSOR, "cursor missing dataset_id")

        select_raw = payload.get("select")
        where_clause = payload.get("where")
        order_spec = payload.get("order")
        format_spec = payload.get("format", {"type": "tsv", "header": True})
        budget = Budget.from_dict(payload.get("budget"))
        offset = payload.get("offset", 0)
        view_id = payload.get("view_id")
        qhash = payload.get("query_hash", "")
    else:
        # ---- Fresh query path ----
        if not dataset_id:
            return error(BAD_REQUEST, "dataset_id is required")

        select_raw = args.get("select")
        where_clause = args.get("where")
        order_spec = args.get("order")
        format_spec = args.get("format", {"type": "tsv", "header": True})
        budget = Budget.from_dict(args.get("budget"))
        offset = 0
        view_id = None
        qhash = ""

    # ---- Validate dataset exists ----
    if not storage.dataset_exists(dataset_id):
        return error(NOT_FOUND, f"dataset not found: {dataset_id}")

    # ---- Get schema ----
    schema = storage.get_dataset_schema(dataset_id)
    schema_fields = {f["name"] for f in schema}

    # ---- Validate DSL ----
    try:
        if where_clause:
            validate_and_compile_where(where_clause, schema_fields)
        if select_raw:
            validate_select(select_raw, schema_fields)
        if order_spec:
            validate_order(order_spec, schema_fields)
    except DSLError as e:
        return error(BAD_DSL, str(e))

    # ---- Parse select columns ----
    if select_raw:
        columns = [parse_select_expr(expr, schema_fields) for expr in select_raw]
    else:
        columns = [
            {"field": f["name"], "alias": f["name"], "transform": None, "transform_arg": None}
            for f in schema
        ]

    # ---- Build canonical query for hashing / cursor ----
    canonical_query = {
        "dataset_id": dataset_id,
        "select": select_raw,
        "where": where_clause,
        "order": order_spec,
        "format": format_spec,
    }
    if not qhash:
        qhash = _query_hash(canonical_query)

    # ---- Create / reuse view_id ----
    if not view_id:
        view_id = generate_id("vw_")
        storage.save_view(view_id, dataset_id, json.dumps(canonical_query, sort_keys=True), qhash)

    # ---- Fetch rows with optional FTS pre-filter ----
    fts_row_ids: set[str] | None = None
    if where_clause and has_fts_predicates(where_clause) and storage.has_fts(dataset_id):
        fts_terms = get_fts_terms(where_clause)
        if fts_terms:
            # Intersect FTS results for all terms (AND semantics)
            fts_row_ids = None
            for term in fts_terms:
                try:
                    ids = storage.search_fts(dataset_id, term)
                except Exception:
                    ids = set()
                if fts_row_ids is None:
                    fts_row_ids = ids
                else:
                    fts_row_ids &= ids

    if fts_row_ids is not None:
        all_rows = storage.fetch_row_ids(dataset_id, fts_row_ids)
    else:
        all_rows = storage.fetch_rows(dataset_id)

    # ---- Apply where filter in Python ----
    if where_clause:
        if fts_row_ids is not None:
            # FTS already pre-filtered; strip ~ predicates to avoid double-match
            non_fts_clause = _strip_fts_predicates(where_clause)
            if non_fts_clause:
                all_rows = [r for r in all_rows if matches_where(r, non_fts_clause)]
        else:
            all_rows = [r for r in all_rows if matches_where(r, where_clause)]

    # ---- Apply order ----
    all_rows = _sort_rows(all_rows, order_spec)

    # ---- Paginate: slice from offset ----
    remaining = all_rows[offset:]

    # ---- Compile TSV within budget ----
    include_header = format_spec.get("header", True) if isinstance(format_spec, dict) else True
    content, rows_returned = compile_tsv(remaining, columns, budget, include_header=include_header)

    # ---- next_cursor ----
    new_offset = offset + rows_returned
    has_more = new_offset < len(all_rows)
    next_cursor = None
    next_suggested_call = None
    if has_more:
        cursor_payload = {
            "dataset_id": dataset_id,
            "select": select_raw,
            "where": where_clause,
            "order": order_spec,
            "format": format_spec,
            "budget": budget.to_dict(),
            "offset": new_offset,
            "query_hash": qhash,
            "view_id": view_id,
        }
        next_cursor = cur.encode(cursor_payload)
        next_suggested_call = {
            "tool": "view",
            "args": {"dataset_id": dataset_id, "cursor": next_cursor},
        }

    return success({
        "content_type": "text/tab-separated-values",
        "content": content,
        "row_count_returned": rows_returned,
        "estimated_chars": len(content),
        "view_id": view_id,
        "next_cursor": next_cursor,
        "next_suggested_call": next_suggested_call,
    })


def _strip_fts_predicates(clause: dict | None) -> dict | None:
    """Remove ~ predicates from a where clause (FTS already handled)."""
    if clause is None:
        return None

    if "and" in clause:
        children = [_strip_fts_predicates(c) for c in clause["and"]]
        children = [c for c in children if c is not None]
        if not children:
            return None
        if len(children) == 1:
            return children[0]
        return {"and": children}

    if "or" in clause:
        children = [_strip_fts_predicates(c) for c in clause["or"]]
        children = [c for c in children if c is not None]
        if not children:
            return None
        if len(children) == 1:
            return children[0]
        return {"or": children}

    # Leaf predicate — drop if it's a ~ op
    if clause.get("op") == "~":
        return None
    return clause
