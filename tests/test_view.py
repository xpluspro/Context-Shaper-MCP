"""Tests for the view tool — pagination, budget, cursor integration."""

import os

import pytest

from context_shaper.cursor import encode
from context_shaper.storage import Storage
from context_shaper.tools.view import handle_view

# Use a fixed HMAC key for all tests
HMAC_KEY = "test-view-key"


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
    ds_id = storage.seed_dataset(rows, dataset_id="ds_small", primary_key="id")
    return ds_id


@pytest.fixture
def large_dataset(storage):
    """500-row dataset that exceeds default budget."""
    rows = [
        {"id": str(i), "title": f"Article number {i} with some extra text padding here", "body": f"Body content for row {i}. " * 5}
        for i in range(500)
    ]
    ds_id = storage.seed_dataset(rows, dataset_id="ds_large", primary_key="id")
    return ds_id


class TestViewBasic:
    def test_basic_view(self, storage, small_dataset):
        result = handle_view({"dataset_id": small_dataset}, storage)
        assert result["ok"] is True
        data = result["data"]
        assert data["content_type"] == "text/tab-separated-values"
        assert data["row_count_returned"] == 5
        assert "id\t" in data["content"]

    def test_view_select_subset(self, storage, small_dataset):
        result = handle_view({"dataset_id": small_dataset, "select": ["id", "title"]}, storage)
        assert result["ok"] is True
        header = result["data"]["content"].split("\n")[0]
        assert header == "id\ttitle"
        assert "score" not in header

    def test_view_not_found(self, storage):
        result = handle_view({"dataset_id": "ds_nonexistent"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"

    def test_view_missing_dataset_id(self, storage):
        result = handle_view({}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"

    def test_view_content_type(self, storage, small_dataset):
        result = handle_view({"dataset_id": small_dataset}, storage)
        assert result["data"]["content_type"] == "text/tab-separated-values"


class TestViewBudget:
    def test_budget_bound(self, storage, large_dataset):
        budget = {"max_chars": 500, "reserve_chars": 50}
        result = handle_view({"dataset_id": large_dataset, "budget": budget}, storage)
        assert result["ok"] is True
        assert len(result["data"]["content"]) <= 450  # effective = 500 - 50

    def test_default_budget(self, storage, large_dataset):
        result = handle_view({"dataset_id": large_dataset}, storage)
        assert result["ok"] is True
        assert len(result["data"]["content"]) <= 12000 - 800

    def test_each_page_within_budget(self, storage, large_dataset):
        """Every page must satisfy len(content) <= max_chars."""
        budget = {"max_chars": 800, "reserve_chars": 100}
        max_pages = 200
        cursor = None
        for _ in range(max_pages):
            args = {"dataset_id": large_dataset, "budget": budget}
            if cursor:
                args["cursor"] = cursor
            result = handle_view(args, storage)
            assert result["ok"] is True
            assert len(result["data"]["content"]) <= 800 - 100
            cursor = result["data"]["next_cursor"]
            if cursor is None:
                break


class TestViewPagination:
    def test_pagination_complete(self, storage, large_dataset):
        """Concatenating all pages reproduces the full result set."""
        budget = {"max_chars": 1000, "reserve_chars": 100}
        all_rows_content: list[str] = []
        cursor = None
        total_rows = 0
        max_pages = 500

        for page in range(max_pages):
            args = {"dataset_id": large_dataset, "budget": budget}
            if cursor:
                args["cursor"] = cursor
            result = handle_view(args, storage)
            assert result["ok"] is True

            content = result["data"]["content"]
            lines = content.split("\n")

            # First page has the header; subsequent pages also have headers
            if page == 0:
                header = lines[0]
            else:
                # Verify same header
                assert lines[0] == header

            # Collect data rows (skip header, skip trailing empty)
            data_lines = [l for l in lines[1:] if l]
            all_rows_content.extend(data_lines)
            total_rows += result["data"]["row_count_returned"]

            cursor = result["data"]["next_cursor"]
            if cursor is None:
                break

        assert total_rows == 500
        assert len(all_rows_content) == 500

    def test_no_cursor_when_all_fit(self, storage, small_dataset):
        result = handle_view(
            {"dataset_id": small_dataset, "budget": {"max_chars": 100000, "reserve_chars": 0}},
            storage,
        )
        assert result["ok"] is True
        assert result["data"]["next_cursor"] is None

    def test_next_suggested_call(self, storage, large_dataset):
        budget = {"max_chars": 500, "reserve_chars": 50}
        result = handle_view({"dataset_id": large_dataset, "budget": budget}, storage)
        assert result["ok"] is True
        assert result["data"]["next_cursor"] is not None
        suggested = result["data"]["next_suggested_call"]
        assert suggested is not None
        assert suggested["tool"] == "view"
        assert "cursor" in suggested["args"]


class TestViewCursor:
    def test_cursor_rejects_tampered(self, storage, large_dataset):
        budget = {"max_chars": 500, "reserve_chars": 50}
        result = handle_view({"dataset_id": large_dataset, "budget": budget}, storage)
        cursor = result["data"]["next_cursor"]
        assert cursor is not None

        # Tamper with the payload part (before the dot) to reliably break HMAC
        parts = cursor.split(".")
        payload_tampered = parts[0][:5] + "XXXX" + parts[0][9:]
        tampered = payload_tampered + "." + parts[1]
        result2 = handle_view({"dataset_id": large_dataset, "cursor": tampered}, storage)
        assert result2["ok"] is False
        assert result2["error"]["code"] == "BAD_CURSOR"

    def test_cursor_ignores_params(self, storage, large_dataset):
        """When cursor is provided, select/where/order are ignored."""
        budget = {"max_chars": 500, "reserve_chars": 50}
        # First page with specific select
        result1 = handle_view(
            {"dataset_id": large_dataset, "select": ["id", "title"], "budget": budget},
            storage,
        )
        cursor = result1["data"]["next_cursor"]
        assert cursor is not None

        # Second page: provide different select, but cursor should win
        result2 = handle_view(
            {"dataset_id": large_dataset, "cursor": cursor, "select": ["id"]},
            storage,
        )
        assert result2["ok"] is True
        # The columns should match page 1 (cursor carries canonical query)
        header1 = result1["data"]["content"].split("\n")[0]
        header2 = result2["data"]["content"].split("\n")[0]
        assert header1 == header2


class TestViewWhere:
    def test_where_eq(self, storage, small_dataset):
        where = {"and": [{"field": "title", "op": "==", "value": "Alpha"}]}
        result = handle_view({"dataset_id": small_dataset, "where": where}, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 1
        assert "Alpha" in result["data"]["content"]

    def test_where_comparison(self, storage, small_dataset):
        where = {"and": [{"field": "score", "op": ">", "value": 15}]}
        result = handle_view({"dataset_id": small_dataset, "where": where}, storage)
        assert result["ok"] is True
        # Rows with score > 15: Beta(20), Gamma(30) = 2 rows
        assert result["data"]["row_count_returned"] == 2

    def test_where_in(self, storage, small_dataset):
        where = {"and": [{"field": "id", "op": "in", "value": ["1", "3", "5"]}]}
        result = handle_view({"dataset_id": small_dataset, "where": where}, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 3


class TestViewFTS:
    """Tests for where ~ operator using FTS5 pre-filtering."""

    @pytest.fixture
    def fts_dataset(self, storage):
        """Dataset with FTS index on title and body fields."""
        rows = [
            {"id": "1", "title": "Python programming", "body": "Learn about decorators and generators"},
            {"id": "2", "title": "JavaScript basics", "body": "Understanding closures and promises"},
            {"id": "3", "title": "Python web frameworks", "body": "Flask and Django tutorial"},
            {"id": "4", "title": "Database design", "body": "SQL normalization and indexing"},
            {"id": "5", "title": "Machine learning", "body": "Python libraries for data science"},
        ]
        ds_id = storage.seed_dataset(
            rows, dataset_id="ds_fts", primary_key="id",
            fts_fields=["title", "body"],
        )
        return ds_id

    def test_fts_match_filters_rows(self, storage, fts_dataset):
        where = {"and": [{"field": "title", "op": "~", "value": "Python"}]}
        result = handle_view({"dataset_id": fts_dataset, "where": where}, storage)
        assert result["ok"] is True
        # Rows 1, 3, 5 have "Python" in title or body (FTS searches combined text)
        assert result["data"]["row_count_returned"] >= 2
        assert "Python" in result["data"]["content"]

    def test_fts_no_match(self, storage, fts_dataset):
        where = {"and": [{"field": "title", "op": "~", "value": "Rustlang"}]}
        result = handle_view({"dataset_id": fts_dataset, "where": where}, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 0

    def test_fts_combined_with_eq(self, storage, fts_dataset):
        """FTS ~ combined with == filter narrows results further."""
        where = {"and": [
            {"field": "title", "op": "~", "value": "Python"},
            {"field": "id", "op": "==", "value": "1"},
        ]}
        result = handle_view({"dataset_id": fts_dataset, "where": where}, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 1
        assert "programming" in result["data"]["content"]

    def test_fts_without_fts_index(self, storage, small_dataset):
        """~ on dataset without FTS falls back to Python substring match."""
        where = {"and": [{"field": "title", "op": "~", "value": "Alpha"}]}
        result = handle_view({"dataset_id": small_dataset, "where": where}, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 1
        assert "Alpha" in result["data"]["content"]


class TestViewOrder:
    def test_order_asc(self, storage, small_dataset):
        result = handle_view(
            {"dataset_id": small_dataset, "select": ["id", "score"], "order": [{"field": "score", "dir": "asc"}]},
            storage,
        )
        assert result["ok"] is True
        lines = [l for l in result["data"]["content"].split("\n") if l]
        scores = [l.split("\t")[1] for l in lines[1:]]  # skip header
        assert scores == ["5", "10", "15", "20", "30"]

    def test_order_desc(self, storage, small_dataset):
        result = handle_view(
            {"dataset_id": small_dataset, "select": ["id", "score"], "order": [{"field": "score", "dir": "desc"}]},
            storage,
        )
        assert result["ok"] is True
        lines = [l for l in result["data"]["content"].split("\n") if l]
        scores = [l.split("\t")[1] for l in lines[1:]]
        assert scores == ["30", "20", "15", "10", "5"]
