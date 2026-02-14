"""Budget-aware TSV compiler and paginator.

The compiler converts rows (list[dict]) into TSV text that fits within
a Budget's effective char limit, respecting max_rows and max_cells caps.
"""

from __future__ import annotations

import re
from typing import Any

from .schemas import Budget


def _sanitize_cell(value: Any) -> str:
    """Convert a value to a TSV-safe string (no tabs or newlines)."""
    if value is None:
        return ""
    s = str(value)
    s = s.replace("\t", " ").replace("\n", " ").replace("\r", "")
    return s


def apply_transform(value: Any, transform: str | None, transform_arg: str | None) -> Any:
    """Apply a select-expression transform to a cell value."""
    if transform is None:
        return value
    if transform == "truncate":
        n = int(transform_arg) if transform_arg else 0
        if value is None:
            return ""
        return str(value)[:n]
    if transform == "lower":
        return str(value).lower() if value is not None else ""
    if transform == "upper":
        return str(value).upper() if value is not None else ""
    if transform == "len":
        return len(str(value)) if value is not None else 0
    if transform == "join":
        sep = transform_arg or ","
        if isinstance(value, list):
            return sep.join(str(v) for v in value)
        if value is None:
            return ""
        return str(value)
    return value


# Regex for parsing select expressions
_TRANSFORM_RE = re.compile(r"^(truncate)\((\d+)\)$")
_TRANSFORM_NOARG_RE = re.compile(r"^(lower|upper|len)\(\)$")
_TRANSFORM_JOIN_RE = re.compile(r"^(join)\((.+)\)$")


def parse_select_expr(expr: str, schema_fields: set[str]) -> dict:
    """Parse a single select expression string.

    Returns a dict with keys: field, alias, transform, transform_arg.
    """
    if ":" not in expr:
        return {"field": expr, "alias": expr, "transform": None, "transform_arg": None}

    left, right = expr.split(":", 1)

    # Check for transforms
    m = _TRANSFORM_RE.match(right)
    if m:
        return {"field": left, "alias": left, "transform": m.group(1), "transform_arg": m.group(2)}

    m = _TRANSFORM_NOARG_RE.match(right)
    if m:
        return {"field": left, "alias": left, "transform": m.group(1), "transform_arg": None}

    m = _TRANSFORM_JOIN_RE.match(right)
    if m:
        return {"field": left, "alias": left, "transform": m.group(1), "transform_arg": m.group(2)}

    # Check for alias:field pattern — right is a known field, left is not
    if right in schema_fields and left not in schema_fields:
        return {"field": right, "alias": left, "transform": None, "transform_arg": None}

    # Treat the whole thing as a field name (field names can theoretically contain colons)
    return {"field": expr, "alias": expr, "transform": None, "transform_arg": None}


def compile_tsv(
    rows: list[dict],
    columns: list[dict],
    budget: Budget,
    include_header: bool = True,
) -> tuple[str, int]:
    """Compile rows into budget-bounded TSV.

    ``columns`` is a list of parsed select expressions (from parse_select_expr).

    Returns (tsv_content, rows_included).
    The returned content is guaranteed to satisfy:
        len(content) <= budget.effective_chars
    and rows_included <= budget.max_rows.
    """
    effective = budget.effective_chars
    max_rows = budget.max_rows
    col_count = len(columns)

    parts: list[str] = []
    char_count = 0
    row_count = 0
    cell_count = 0

    # Header
    if include_header:
        header_line = "\t".join(col["alias"] for col in columns) + "\n"
        if len(header_line) > effective:
            # Header alone exceeds budget — return truncated header
            return header_line[:effective], 0
        parts.append(header_line)
        char_count += len(header_line)

    for row in rows:
        if row_count >= max_rows:
            break

        # Build row line
        cells: list[str] = []
        for col in columns:
            raw = row.get(col["field"])
            transformed = apply_transform(raw, col["transform"], col["transform_arg"])
            cells.append(_sanitize_cell(transformed))

        # Check max_cells
        if cell_count + len(cells) > budget.max_cells:
            break

        line = "\t".join(cells) + "\n"

        # Check char budget
        if char_count + len(line) > effective:
            break

        parts.append(line)
        char_count += len(line)
        row_count += 1
        cell_count += col_count

    return "".join(parts), row_count
