"""Context Shaper MCP server — FastMCP over HTTP."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid

from mcp.server.fastmcp import FastMCP

from .schemas import INTERNAL, error
from .storage import Storage
from .tools.datasets import handle_datasets
from .tools.export import handle_export
from .tools.snapshots import handle_snapshots
from .tools.view import handle_view

logger = logging.getLogger("context_shaper")
logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
)

# ---------------------------------------------------------------------------
# Storage singleton
# ---------------------------------------------------------------------------
_db_path = os.environ.get("CS_DB_PATH", "./data/db.sqlite")
_storage: Storage | None = None


def get_storage() -> Storage:
    global _storage
    if _storage is None:
        # Create parent dir if needed
        parent = os.path.dirname(_db_path)
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        _storage = Storage(_db_path)
    return _storage


# ---------------------------------------------------------------------------
# MCP app
# ---------------------------------------------------------------------------
mcp = FastMCP("Context Shaper MCP")


def _log_call(request_id: str, tool: str, action: str | None, dataset_id: str | None, ok: bool, chars_out: int, rows_out: int, ms: float) -> None:
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "request_id": request_id,
        "tool": tool,
        "action": action,
        "dataset_id": dataset_id,
        "ok": ok,
        "chars_out": chars_out,
        "rows_out": rows_out,
        "ms": round(ms, 2),
    }
    log_path = os.environ.get("CS_LOG_PATH")
    if log_path:
        with open(log_path, "a") as f:
            f.write(json.dumps(entry) + "\n")
    logger.info(json.dumps(entry))


@mcp.tool()
def datasets(action: str, dataset_id: str | None = None, input: dict | None = None, meta: dict | None = None, options: dict | None = None) -> str:
    """Ingest, list, get stats, or delete datasets.

    Actions: ingest, list, get, stats, delete.
    """
    request_id = str(uuid.uuid4())[:8]
    t0 = time.monotonic()
    args = {"action": action, "dataset_id": dataset_id, "input": input, "meta": meta, "options": options}
    result = handle_datasets(args, get_storage())
    ms = (time.monotonic() - t0) * 1000
    _log_call(request_id, "datasets", action, dataset_id, result.get("ok", False), 0, 0, ms)
    return json.dumps(result)


@mcp.tool()
def view(dataset_id: str, select: list[str] | None = None, where: dict | None = None, order: list[dict] | None = None, format: dict | None = None, budget: dict | None = None, cursor: str | None = None) -> str:
    """Produce a budget-bounded, cursor-paginated TSV view of a dataset.

    Supports column projection (select), filtering (where), sorting (order),
    and HMAC-signed cursor pagination. Default output: TSV with header.
    """
    request_id = str(uuid.uuid4())[:8]
    t0 = time.monotonic()
    args = {"dataset_id": dataset_id, "select": select, "where": where, "order": order, "format": format, "budget": budget, "cursor": cursor}
    result = handle_view(args, get_storage())
    ms = (time.monotonic() - t0) * 1000
    data = result.get("data", {})
    _log_call(request_id, "view", None, dataset_id, result.get("ok", False), data.get("estimated_chars", 0), data.get("row_count_returned", 0), ms)
    return json.dumps(result)


@mcp.tool()
def snapshots(action: str, dataset_id: str | None = None, snapshot_id: str | None = None, a: str | None = None, b: str | None = None, mode: str | None = None, select: list[str] | None = None, format: dict | None = None, budget: dict | None = None, cursor: str | None = None) -> str:
    """Create, list, get, delete snapshots, or diff two snapshots.

    Actions: create, diff, get, list, delete.
    """
    request_id = str(uuid.uuid4())[:8]
    t0 = time.monotonic()
    args = {"action": action, "dataset_id": dataset_id, "snapshot_id": snapshot_id, "a": a, "b": b, "mode": mode, "select": select, "format": format, "budget": budget, "cursor": cursor}
    result = handle_snapshots(args, get_storage())
    ms = (time.monotonic() - t0) * 1000
    data = result.get("data", {})
    _log_call(request_id, "snapshots", action, dataset_id, result.get("ok", False), data.get("estimated_chars", 0), data.get("row_count_returned", 0), ms)
    return json.dumps(result)


@mcp.tool()
def export(source: dict, format: dict | None = None, budget: dict | None = None, cursor: str | None = None) -> str:
    """Export data from a dataset, view, diff, or snapshot as TSV/YAML/Markdown.

    All exports are budget-bounded and cursor-paginated.
    """
    request_id = str(uuid.uuid4())[:8]
    t0 = time.monotonic()
    args = {"source": source, "format": format, "budget": budget, "cursor": cursor}
    result = handle_export(args, get_storage())
    ms = (time.monotonic() - t0) * 1000
    data = result.get("data", {})
    _log_call(request_id, "export", None, None, result.get("ok", False), data.get("estimated_chars", 0), data.get("row_count_returned", 0), ms)
    return json.dumps(result)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    mcp.run(transport="streamable-http")
