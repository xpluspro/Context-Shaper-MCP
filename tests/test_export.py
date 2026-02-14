"""Tests for the export tool — sources, formats, budget, cursor pagination."""

import os

import pytest

from context_shaper.storage import Storage
from context_shaper.tools.export import handle_export
from context_shaper.tools.snapshots import handle_snapshots
from context_shaper.tools.view import handle_view

HMAC_KEY = "test-export-key"


@pytest.fixture(autouse=True)
def _set_hmac_key(monkeypatch):
    monkeypatch.setenv("CS_HMAC_KEY", HMAC_KEY)


@pytest.fixture
def storage():
    s = Storage(":memory:")
    yield s
    s.close()


@pytest.fixture
def small_dataset(storage):
    """5-row dataset with fields id, title, score."""
    rows = [
        {"id": "1", "title": "Alpha", "score": 10},
        {"id": "2", "title": "Beta", "score": 20},
        {"id": "3", "title": "Gamma", "score": 30},
        {"id": "4", "title": "Delta", "score": 5},
        {"id": "5", "title": "Epsilon", "score": 15},
    ]
    return storage.seed_dataset(rows, dataset_id="ds_exp", primary_key="id")


@pytest.fixture
def large_dataset(storage):
    """200-row dataset for pagination testing."""
    rows = [
        {"id": str(i), "title": f"Article {i} with padding text", "score": i}
        for i in range(200)
    ]
    return storage.seed_dataset(rows, dataset_id="ds_explarge", primary_key="id")


# ===========================================================================
# Export from dataset — TSV (default)
# ===========================================================================

class TestExportDatasetTSV:
    def test_basic_tsv(self, storage, small_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": small_dataset},
        }, storage)
        assert result["ok"] is True
        assert result["data"]["content_type"] == "text/tab-separated-values"
        assert result["data"]["row_count_returned"] == 5
        assert "id\t" in result["data"]["content"]

    def test_dataset_not_found(self, storage):
        result = handle_export({
            "source": {"type": "dataset", "id": "ds_nope"},
        }, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"


# ===========================================================================
# Export from dataset — Markdown
# ===========================================================================

class TestExportMarkdown:
    def test_markdown_content_type(self, storage, small_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": small_dataset},
            "format": {"type": "markdown", "style": "plain"},
        }, storage)
        assert result["ok"] is True
        assert result["data"]["content_type"] == "text/markdown"

    def test_markdown_table_structure(self, storage, small_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": small_dataset},
            "format": {"type": "markdown", "style": "plain"},
        }, storage)
        content = result["data"]["content"]
        lines = [l for l in content.split("\n") if l]
        # First line is header: | id | title | score |
        assert lines[0].startswith("|")
        assert "id" in lines[0]
        # Second line is separator: | --- | --- | --- |
        assert "---" in lines[1]
        # Data rows follow
        assert len(lines) >= 7  # header + sep + 5 data rows

    def test_markdown_report_table(self, storage, small_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": small_dataset},
            "format": {"type": "markdown", "style": "report_table"},
        }, storage)
        content = result["data"]["content"]
        # Should include title header and footer
        assert "##" in content
        assert "5 of 5 rows" in content
        assert "3 columns" in content

    def test_markdown_budget_enforced(self, storage, large_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": large_dataset},
            "format": {"type": "markdown", "style": "plain"},
            "budget": {"max_chars": 500, "reserve_chars": 50},
        }, storage)
        assert result["ok"] is True
        assert len(result["data"]["content"]) <= 500 - 50

    def test_markdown_pagination(self, storage, large_dataset):
        """Multi-page markdown export via cursor."""
        budget = {"max_chars": 800, "reserve_chars": 100}
        total_rows = 0
        cursor = None
        max_pages = 500

        for _ in range(max_pages):
            args = {
                "source": {"type": "dataset", "id": large_dataset},
                "format": {"type": "markdown", "style": "plain"},
                "budget": budget,
            }
            if cursor:
                args = {"cursor": cursor}
            result = handle_export(args, storage)
            assert result["ok"] is True
            assert result["data"]["content_type"] == "text/markdown"
            assert len(result["data"]["content"]) <= 800 - 100
            total_rows += result["data"]["row_count_returned"]
            cursor = result["data"]["next_cursor"]
            if cursor is None:
                break

        assert total_rows == 200


# ===========================================================================
# Export from dataset — YAML
# ===========================================================================

class TestExportYAML:
    def test_yaml_content_type(self, storage, small_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": small_dataset},
            "format": {"type": "yaml"},
        }, storage)
        assert result["ok"] is True
        assert result["data"]["content_type"] == "text/yaml"

    def test_yaml_structure(self, storage, small_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": small_dataset},
            "format": {"type": "yaml"},
        }, storage)
        content = result["data"]["content"]
        assert content.startswith("- ")
        assert "id:" in content
        assert "title:" in content

    def test_yaml_budget_enforced(self, storage, large_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": large_dataset},
            "format": {"type": "yaml"},
            "budget": {"max_chars": 500, "reserve_chars": 50},
        }, storage)
        assert result["ok"] is True
        assert len(result["data"]["content"]) <= 500 - 50


# ===========================================================================
# Export from snapshot
# ===========================================================================

class TestExportSnapshot:
    def test_snapshot_export(self, storage, small_dataset):
        snap = handle_snapshots({"action": "create", "dataset_id": small_dataset}, storage)
        snap_id = snap["data"]["snapshot_id"]

        result = handle_export({
            "source": {"type": "snapshot", "id": snap_id},
        }, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 5

    def test_snapshot_not_found(self, storage):
        result = handle_export({
            "source": {"type": "snapshot", "id": "sn_nope"},
        }, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"


# ===========================================================================
# Export from view
# ===========================================================================

class TestExportView:
    def test_view_export(self, storage, small_dataset):
        # First create a view by running a view query
        view_result = handle_view({
            "dataset_id": small_dataset,
            "select": ["id", "title"],
        }, storage)
        view_id = view_result["data"]["view_id"]

        result = handle_export({
            "source": {"type": "view", "id": view_id},
        }, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 5
        content = result["data"]["content"]
        # Should have projected columns only
        header = content.split("\n")[0]
        assert "id" in header
        assert "title" in header

    def test_view_not_found(self, storage):
        result = handle_export({
            "source": {"type": "view", "id": "vw_nope"},
        }, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"


# ===========================================================================
# Export from diff
# ===========================================================================

class TestExportDiff:
    def test_diff_export(self, storage, small_dataset):
        snap_a = handle_snapshots({"action": "create", "dataset_id": small_dataset}, storage)
        storage.insert_row(small_dataset, "6", {"id": "6", "title": "Zeta", "score": 60})
        storage.delete_row(small_dataset, "3")
        snap_b = handle_snapshots({"action": "create", "dataset_id": small_dataset}, storage)

        result = handle_export({
            "source": {
                "type": "diff",
                "id": "diff",
                "a": snap_a["data"]["snapshot_id"],
                "b": snap_b["data"]["snapshot_id"],
            },
        }, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 2  # ADD + DEL
        content = result["data"]["content"]
        assert "op" in content.split("\n")[0]  # header has op column
        assert "ADD" in content
        assert "DEL" in content

    def test_diff_markdown_export(self, storage, small_dataset):
        snap_a = handle_snapshots({"action": "create", "dataset_id": small_dataset}, storage)
        storage.insert_row(small_dataset, "6", {"id": "6", "title": "Zeta", "score": 60})
        snap_b = handle_snapshots({"action": "create", "dataset_id": small_dataset}, storage)

        result = handle_export({
            "source": {
                "type": "diff",
                "id": "diff",
                "a": snap_a["data"]["snapshot_id"],
                "b": snap_b["data"]["snapshot_id"],
            },
            "format": {"type": "markdown", "style": "report_table"},
        }, storage)
        assert result["ok"] is True
        assert result["data"]["content_type"] == "text/markdown"
        assert "ADD" in result["data"]["content"]


# ===========================================================================
# Budget enforcement across formats
# ===========================================================================

class TestExportBudget:
    def test_tsv_budget(self, storage, large_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": large_dataset},
            "budget": {"max_chars": 600, "reserve_chars": 50},
        }, storage)
        assert result["ok"] is True
        assert len(result["data"]["content"]) <= 600 - 50

    def test_yaml_budget(self, storage, large_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": large_dataset},
            "format": {"type": "yaml"},
            "budget": {"max_chars": 600, "reserve_chars": 50},
        }, storage)
        assert result["ok"] is True
        assert len(result["data"]["content"]) <= 600 - 50

    def test_markdown_budget(self, storage, large_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": large_dataset},
            "format": {"type": "markdown"},
            "budget": {"max_chars": 600, "reserve_chars": 50},
        }, storage)
        assert result["ok"] is True
        assert len(result["data"]["content"]) <= 600 - 50


# ===========================================================================
# Multi-page export via cursor
# ===========================================================================

class TestExportPagination:
    def test_tsv_pagination_complete(self, storage, large_dataset):
        """Concatenating all TSV pages reproduces full dataset."""
        budget = {"max_chars": 800, "reserve_chars": 100}
        total_rows = 0
        cursor = None
        max_pages = 500

        for _ in range(max_pages):
            args = {
                "source": {"type": "dataset", "id": large_dataset},
                "budget": budget,
            }
            if cursor:
                args = {"cursor": cursor}
            result = handle_export(args, storage)
            assert result["ok"] is True
            assert len(result["data"]["content"]) <= 800 - 100
            total_rows += result["data"]["row_count_returned"]
            cursor = result["data"]["next_cursor"]
            if cursor is None:
                break

        assert total_rows == 200

    def test_yaml_pagination_complete(self, storage, large_dataset):
        budget = {"max_chars": 800, "reserve_chars": 100}
        total_rows = 0
        cursor = None
        max_pages = 500

        for _ in range(max_pages):
            args = {
                "source": {"type": "dataset", "id": large_dataset},
                "format": {"type": "yaml"},
                "budget": budget,
            }
            if cursor:
                args = {"cursor": cursor}
            result = handle_export(args, storage)
            assert result["ok"] is True
            assert len(result["data"]["content"]) <= 800 - 100
            total_rows += result["data"]["row_count_returned"]
            cursor = result["data"]["next_cursor"]
            if cursor is None:
                break

        assert total_rows == 200

    def test_no_cursor_when_all_fit(self, storage, small_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": small_dataset},
            "budget": {"max_chars": 100000, "reserve_chars": 0},
        }, storage)
        assert result["ok"] is True
        assert result["data"]["next_cursor"] is None

    def test_next_suggested_call(self, storage, large_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": large_dataset},
            "budget": {"max_chars": 500, "reserve_chars": 50},
        }, storage)
        assert result["ok"] is True
        if result["data"]["next_cursor"]:
            suggested = result["data"]["next_suggested_call"]
            assert suggested is not None
            assert suggested["tool"] == "export"
            assert "cursor" in suggested["args"]


# ===========================================================================
# Cursor tamper detection
# ===========================================================================

class TestExportCursor:
    def test_cursor_rejects_tampered(self, storage, large_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": large_dataset},
            "budget": {"max_chars": 500, "reserve_chars": 50},
        }, storage)
        cursor = result["data"]["next_cursor"]
        assert cursor is not None

        parts = cursor.split(".")
        payload_tampered = parts[0][:5] + "XXXX" + parts[0][9:]
        tampered = payload_tampered + "." + parts[1]
        result2 = handle_export({"cursor": tampered}, storage)
        assert result2["ok"] is False
        assert result2["error"]["code"] == "BAD_CURSOR"


# ===========================================================================
# Error handling
# ===========================================================================

class TestExportErrors:
    def test_missing_source(self, storage):
        result = handle_export({}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"

    def test_invalid_source_type(self, storage):
        result = handle_export({
            "source": {"type": "bogus", "id": "x"},
        }, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"

    def test_unsupported_format(self, storage, small_dataset):
        result = handle_export({
            "source": {"type": "dataset", "id": small_dataset},
            "format": {"type": "xml"},
        }, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"

    def test_missing_source_id(self, storage):
        result = handle_export({
            "source": {"type": "dataset"},
        }, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"
