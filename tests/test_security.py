"""Tests for previously vulnerable paths identified in security review."""

import os

import pytest

from context_shaper.dsl import (
    DSLError,
    MAX_NESTING_DEPTH,
    sanitize_fts_query,
    validate_where,
)
from context_shaper.cursor import CursorError, decode, encode
from context_shaper.schemas import error
from context_shaper.storage import Storage
from context_shaper.tools.datasets import handle_datasets
from context_shaper.tools.export import handle_export, _md_safe_title
from context_shaper.tools.view import handle_view

HMAC_KEY = "test-security-key"


@pytest.fixture(autouse=True)
def _set_hmac_key(monkeypatch):
    monkeypatch.setenv("CS_HMAC_KEY", HMAC_KEY)


@pytest.fixture
def storage():
    s = Storage(":memory:")
    yield s
    s.close()


@pytest.fixture
def dataset(storage):
    rows = [
        {"id": "1", "title": "Hello", "score": 10},
        {"id": "2", "title": "World", "score": 20},
    ]
    return storage.seed_dataset(rows, dataset_id="ds_sec", primary_key="id", fts_fields=["title"])


# ===========================================================================
# FTS injection prevention
# ===========================================================================

class TestFTSSanitization:
    def test_fts_strips_special_chars(self):
        """FTS5 operators like *, ^, +, (), {} are stripped."""
        result = sanitize_fts_query('hello* AND (world OR "test")')
        # Should not contain any FTS5 operators
        assert "*" not in result
        assert "(" not in result
        assert ")" not in result
        assert '"' not in result
        # AND, OR are also stripped
        assert "AND" not in result
        assert "OR" not in result

    def test_fts_strips_braces_and_colon(self):
        """Curly braces and colons are stripped (column filters in FTS5)."""
        result = sanitize_fts_query("title:{hello}")
        assert "{" not in result
        assert "}" not in result
        assert ":" not in result

    def test_fts_strips_backslash(self):
        result = sanitize_fts_query("hello\\world")
        assert "\\" not in result

    def test_fts_strips_at_sign(self):
        result = sanitize_fts_query("hello@world")
        assert "@" not in result

    def test_fts_truncates_long_values(self):
        long_value = "a" * 1000
        result = sanitize_fts_query(long_value)
        assert len(result) <= 500

    def test_fts_query_used_safely_in_view(self, storage, dataset):
        """A ~ predicate with FTS operators doesn't crash the FTS query."""
        result = handle_view({
            "dataset_id": dataset,
            "where": {"field": "title", "op": "~", "value": 'Hello* AND NOT "World"'},
        }, storage)
        assert result["ok"] is True


# ===========================================================================
# DSL nesting depth enforcement
# ===========================================================================

class TestDSLNestingDepth:
    def test_rejects_deeply_nested_where(self):
        """Where clauses exceeding MAX_NESTING_DEPTH are rejected."""
        clause = {"field": "id", "op": "==", "value": "1"}
        # Build a deeply nested and clause
        for _ in range(MAX_NESTING_DEPTH + 1):
            clause = {"and": [clause]}
        with pytest.raises(DSLError, match="max nesting depth"):
            validate_where(clause, {"id"})

    def test_accepts_within_depth_limit(self):
        clause = {"field": "id", "op": "==", "value": "1"}
        # Build nested clause just within the limit
        for _ in range(MAX_NESTING_DEPTH - 1):
            clause = {"and": [clause]}
        validate_where(clause, {"id"})

    def test_rejects_unknown_field(self):
        clause = {"field": "nonexistent", "op": "==", "value": "1"}
        with pytest.raises(DSLError, match="unknown field"):
            validate_where(clause, {"id"})

    def test_rejects_unknown_predicate_keys(self):
        clause = {"field": "id", "op": "==", "value": "1", "extra": True}
        with pytest.raises(DSLError, match="unexpected keys"):
            validate_where(clause, {"id"})


# ===========================================================================
# DSL value type validation
# ===========================================================================

class TestDSLValueTypes:
    def test_prefix_requires_string(self):
        clause = {"field": "id", "op": "prefix", "value": 123}
        with pytest.raises(DSLError, match="invalid value type"):
            validate_where(clause, {"id"})

    def test_comparison_rejects_list(self):
        clause = {"field": "id", "op": ">", "value": [1, 2]}
        with pytest.raises(DSLError, match="invalid value type"):
            validate_where(clause, {"id"})

    def test_tilde_requires_string(self):
        clause = {"field": "id", "op": "~", "value": 123}
        with pytest.raises(DSLError, match="invalid value type"):
            validate_where(clause, {"id"})


# ===========================================================================
# Cursor hardening
# ===========================================================================

class TestCursorHardening:
    def test_rejects_oversized_cursor(self):
        """Cursor strings beyond max length are rejected."""
        huge_cursor = "a" * 70_000
        with pytest.raises(CursorError, match="maximum length"):
            decode(huge_cursor)

    def test_rejects_no_dot_cursor(self):
        with pytest.raises(CursorError, match="invalid cursor format"):
            decode("nodothere")

    def test_rejects_multi_dot_cursor(self):
        with pytest.raises(CursorError, match="invalid cursor format"):
            decode("a.b.c")


# ===========================================================================
# Error message bounding
# ===========================================================================

class TestErrorBounding:
    def test_long_error_message_truncated(self):
        long_id = "x" * 500
        result = error("NOT_FOUND", f"dataset not found: {long_id}")
        msg = result["error"]["message"]
        assert len(msg) <= 203  # 200 + "..."


# ===========================================================================
# Markdown injection prevention
# ===========================================================================

class TestMarkdownSafety:
    def test_md_safe_title_strips_html(self):
        title = '<script>alert("xss")</script>'
        result = _md_safe_title(title)
        assert "<" not in result
        assert ">" not in result

    def test_md_safe_title_strips_links(self):
        title = "[Click here](https://evil.com)"
        result = _md_safe_title(title)
        assert "[" not in result
        assert "]" not in result
        assert "(" not in result
        assert ")" not in result

    def test_md_safe_title_truncates(self):
        title = "A" * 300
        result = _md_safe_title(title)
        assert len(result) <= 203  # 200 + "..."

    def test_md_safe_title_strips_newlines(self):
        title = "Line1\nLine2\rLine3"
        result = _md_safe_title(title)
        assert "\n" not in result
        assert "\r" not in result


# ===========================================================================
# Ingest max_rows cap
# ===========================================================================

class TestIngestMaxRows:
    def test_rejects_over_max_rows(self, storage):
        """Ingest rejects when row count exceeds max_rows."""
        rows_data = "\n".join(f'{{"id": {i}}}' for i in range(110))
        result = handle_datasets({
            "action": "ingest",
            "input": {"data": rows_data, "type": "jsonl"},
            "options": {"max_rows": 100},
        }, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "TOO_LARGE"
        assert "max_rows" in result["error"]["message"]

    def test_accepts_within_max_rows(self, storage):
        rows_data = "\n".join(f'{{"id": {i}}}' for i in range(50))
        result = handle_datasets({
            "action": "ingest",
            "input": {"data": rows_data, "type": "jsonl"},
            "options": {"max_rows": 100},
        }, storage)
        assert result["ok"] is True


# ===========================================================================
# Export markdown title sanitization end-to-end
# ===========================================================================

class TestExportMarkdownTitleSafe:
    def test_export_report_table_with_html_in_meta(self, storage):
        """Export with HTML in dataset title sanitizes it in markdown output."""
        rows = [{"id": "1", "name": "test"}]
        ds_id = storage.seed_dataset(
            rows, dataset_id="ds_htmltitle", primary_key="id",
            meta={"title": '<img src=x onerror=alert(1)>'},
        )
        result = handle_export({
            "source": {"type": "dataset", "id": ds_id},
            "format": {"type": "markdown", "style": "report_table"},
        }, storage)
        assert result["ok"] is True
        content = result["data"]["content"]
        assert "<" not in content
        assert ">" not in content
