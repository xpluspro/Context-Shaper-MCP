"""DSL validation for where / select / order clauses.

Where clauses are validated and checked, but actual filtering happens in
Python (rows are stored as compressed JSON).  FTS predicates (~) are
extracted so the view tool can query the FTS index first.
"""

from __future__ import annotations

import re
from typing import Any

from .schemas import BAD_DSL

ALLOWED_OPS = {"==", "!=", ">", ">=", "<", "<=", "in", "~", "prefix"}
MAX_NESTING_DEPTH = 8

# FTS5 special tokens to strip for safe MATCH queries
_FTS_SPECIAL = re.compile(r'[*"()+\-^{}\\:@]')
_FTS_KEYWORDS = re.compile(r"\b(NEAR|AND|OR|NOT)\b", re.IGNORECASE)

# Max length for FTS query values to prevent abuse
_MAX_FTS_VALUE_LEN = 500


class DSLError(Exception):
    """Raised for invalid DSL input."""


# ---------------------------------------------------------------------------
# FTS sanitization
# ---------------------------------------------------------------------------

def sanitize_fts_query(value: str) -> str:
    """Sanitize a user-provided value for FTS5 MATCH.

    Strips FTS5 operators and keywords to prevent injection.
    Truncates to _MAX_FTS_VALUE_LEN to prevent abuse.
    """
    # Truncate to prevent abuse
    value = value[:_MAX_FTS_VALUE_LEN]
    result = _FTS_SPECIAL.sub(" ", value)
    result = _FTS_KEYWORDS.sub(" ", result)
    result = " ".join(result.split())  # collapse whitespace
    return result.strip()


# ---------------------------------------------------------------------------
# Where clause validation
# ---------------------------------------------------------------------------

def validate_where(
    clause: dict | None,
    schema_fields: set[str],
    *,
    _depth: int = 0,
) -> None:
    """Validate a where AST. Raises DSLError on invalid input."""
    if clause is None:
        return

    if _depth > MAX_NESTING_DEPTH:
        raise DSLError(f"where clause exceeds max nesting depth of {MAX_NESTING_DEPTH}")

    # Compound node
    if "and" in clause or "or" in clause:
        if "and" in clause and "or" in clause:
            raise DSLError("clause cannot have both 'and' and 'or'")

        op_key = "and" if "and" in clause else "or"
        children = clause[op_key]

        extra_keys = set(clause.keys()) - {op_key}
        if extra_keys:
            raise DSLError(f"unknown clause key: {extra_keys}")

        if not isinstance(children, list) or len(children) == 0:
            raise DSLError("empty and/or clause")

        for child in children:
            validate_where(child, schema_fields, _depth=_depth + 1)
        return

    # Leaf predicate
    expected_keys = {"field", "op", "value"}
    extra = set(clause.keys()) - expected_keys
    if extra:
        raise DSLError(f"unexpected keys in predicate: {extra}")

    field = clause.get("field")
    op = clause.get("op")
    value = clause.get("value")

    if not field or not op:
        raise DSLError("predicate must have 'field' and 'op'")

    if op not in ALLOWED_OPS:
        raise DSLError(f"unknown operator: {op}")

    if field not in schema_fields:
        raise DSLError(f"unknown field: {field}")

    if op == "in":
        if not isinstance(value, list):
            raise DSLError("invalid value type for op in")
    elif op == "~":
        if not isinstance(value, str):
            raise DSLError("invalid value type for op ~")
    elif op == "prefix":
        if not isinstance(value, str):
            raise DSLError("invalid value type for op prefix")
    elif op in (">", ">=", "<", "<="):
        if not isinstance(value, (int, float, str)):
            raise DSLError(f"invalid value type for op {op}")
    # == and != accept any scalar value type


# Keep backward-compatible name used by view.py
def validate_and_compile_where(
    clause: dict | None,
    schema_fields: set[str],
    *,
    _depth: int = 0,
) -> tuple[str, list[Any]]:
    """Validate where and return dummy SQL (filtering is done in Python)."""
    validate_where(clause, schema_fields, _depth=_depth)
    return "1=1", []


# ---------------------------------------------------------------------------
# Python-side where filter
# ---------------------------------------------------------------------------

def _extract_fts_values(clause: dict | None) -> list[str]:
    """Recursively extract all ~ predicate values from a where AST."""
    if clause is None:
        return []
    if "and" in clause:
        result = []
        for child in clause["and"]:
            result.extend(_extract_fts_values(child))
        return result
    if "or" in clause:
        result = []
        for child in clause["or"]:
            result.extend(_extract_fts_values(child))
        return result
    if clause.get("op") == "~":
        return [str(clause.get("value", ""))]
    return []


def has_fts_predicates(clause: dict | None) -> bool:
    """Return True if the where clause contains any ~ operators."""
    return len(_extract_fts_values(clause)) > 0


def get_fts_terms(clause: dict | None) -> list[str]:
    """Return sanitized FTS query terms from all ~ predicates."""
    raw = _extract_fts_values(clause)
    return [sanitize_fts_query(v) for v in raw if sanitize_fts_query(v)]


def matches_where(row: dict, clause: dict | None) -> bool:
    """Evaluate a where AST against a single row dict. Returns True if row matches."""
    if clause is None:
        return True

    if "and" in clause:
        return all(matches_where(row, child) for child in clause["and"])
    if "or" in clause:
        return any(matches_where(row, child) for child in clause["or"])

    field = clause["field"]
    op = clause["op"]
    value = clause["value"]
    row_val = row.get(field)

    if op == "==":
        return row_val == value
    if op == "!=":
        return row_val != value
    if op == "in":
        return row_val in (value if isinstance(value, list) else [value])
    if op == "prefix":
        return str(row_val).startswith(str(value)) if row_val is not None else False
    if op == "~":
        # For FTS-backed datasets the FTS index pre-filters row_ids,
        # so by the time we reach here the row already matched FTS.
        # For non-FTS datasets, fall back to substring match.
        if row_val is None:
            return False
        sanitized = sanitize_fts_query(str(value))
        if not sanitized:
            return False
        # Simple substring match (case-insensitive) as fallback
        return sanitized.lower() in str(row_val).lower()
    if op in (">", ">=", "<", "<="):
        if row_val is None:
            return False
        try:
            if op == ">":
                return row_val > value
            if op == ">=":
                return row_val >= value
            if op == "<":
                return row_val < value
            if op == "<=":
                return row_val <= value
        except TypeError:
            return False

    return True


# ---------------------------------------------------------------------------
# Select expression validation
# ---------------------------------------------------------------------------

def validate_select(select: list[str] | None, schema_fields: set[str]) -> None:
    """Validate select expressions. Raises DSLError on invalid input."""
    if not select:
        return
    from .budget import parse_select_expr

    seen_aliases: set[str] = set()
    for expr in select:
        parsed = parse_select_expr(expr, schema_fields)
        if parsed["field"] not in schema_fields:
            raise DSLError(f"unknown field in select: {parsed['field']}")
        if parsed["alias"] in seen_aliases:
            raise DSLError(f"duplicate column name: {parsed['alias']}")
        seen_aliases.add(parsed["alias"])


# ---------------------------------------------------------------------------
# Order validation
# ---------------------------------------------------------------------------

def validate_order(order: list[dict] | None, schema_fields: set[str]) -> None:
    """Validate order spec. Raises DSLError on invalid input."""
    if not order:
        return
    for item in order:
        f = item.get("field")
        d = item.get("dir", "asc")
        if f not in schema_fields:
            raise DSLError(f"unknown field in order: {f}")
        if d not in ("asc", "desc"):
            raise DSLError(f"invalid sort direction: {d}")
