"""Tests for the snapshots tool — create, list, get, delete, diff with budget pagination."""

import os

import pytest

from context_shaper.storage import Storage
from context_shaper.tools.snapshots import handle_snapshots

HMAC_KEY = "test-snap-key"


@pytest.fixture(autouse=True)
def _set_hmac_key(monkeypatch):
    monkeypatch.setenv("CS_HMAC_KEY", HMAC_KEY)


@pytest.fixture
def storage():
    s = Storage(":memory:")
    yield s
    s.close()


@pytest.fixture
def base_dataset(storage):
    """Seed a dataset with 5 rows using primary_key='id'."""
    rows = [
        {"id": "1", "title": "Alpha", "score": 10},
        {"id": "2", "title": "Beta", "score": 20},
        {"id": "3", "title": "Gamma", "score": 30},
        {"id": "4", "title": "Delta", "score": 5},
        {"id": "5", "title": "Epsilon", "score": 15},
    ]
    return storage.seed_dataset(rows, dataset_id="ds_snap", primary_key="id")


# ===========================================================================
# Create
# ===========================================================================

class TestSnapshotCreate:
    def test_create_snapshot(self, storage, base_dataset):
        result = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        assert result["ok"] is True
        data = result["data"]
        assert data["snapshot_id"].startswith("sn_")
        assert data["dataset_id"] == base_dataset
        assert data["row_count"] == 5
        assert data["fingerprint"].startswith("sha256:")
        assert "created_at" in data
        assert data["next_suggested_call"]["tool"] == "snapshots"

    def test_create_dataset_not_found(self, storage):
        result = handle_snapshots({"action": "create", "dataset_id": "ds_nope"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"

    def test_create_missing_dataset_id(self, storage):
        result = handle_snapshots({"action": "create"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"

    def test_fingerprint_deterministic(self, storage, base_dataset):
        r1 = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        r2 = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        assert r1["data"]["fingerprint"] == r2["data"]["fingerprint"]

    def test_fingerprint_changes_after_mutation(self, storage, base_dataset):
        r1 = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        storage.update_row(base_dataset, "1", {"id": "1", "title": "Changed", "score": 99})
        r2 = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        assert r1["data"]["fingerprint"] != r2["data"]["fingerprint"]


# ===========================================================================
# List
# ===========================================================================

class TestSnapshotList:
    def test_list_empty(self, storage, base_dataset):
        result = handle_snapshots({"action": "list", "dataset_id": base_dataset}, storage)
        assert result["ok"] is True
        assert result["data"]["snapshots"] == []

    def test_list_after_create(self, storage, base_dataset):
        handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        result = handle_snapshots({"action": "list", "dataset_id": base_dataset}, storage)
        assert result["ok"] is True
        assert len(result["data"]["snapshots"]) == 2

    def test_list_dataset_not_found(self, storage):
        result = handle_snapshots({"action": "list", "dataset_id": "ds_nope"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"


# ===========================================================================
# Get
# ===========================================================================

class TestSnapshotGet:
    def test_get(self, storage, base_dataset):
        create_result = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        snap_id = create_result["data"]["snapshot_id"]
        result = handle_snapshots({"action": "get", "snapshot_id": snap_id}, storage)
        assert result["ok"] is True
        assert result["data"]["snapshot_id"] == snap_id
        assert result["data"]["row_count"] == 5

    def test_get_not_found(self, storage):
        result = handle_snapshots({"action": "get", "snapshot_id": "sn_nope"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"


# ===========================================================================
# Delete
# ===========================================================================

class TestSnapshotDelete:
    def test_delete(self, storage, base_dataset):
        create_result = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        snap_id = create_result["data"]["snapshot_id"]
        result = handle_snapshots({"action": "delete", "snapshot_id": snap_id}, storage)
        assert result["ok"] is True
        assert result["data"]["deleted"] == snap_id
        assert result["data"]["rows_removed"] == 5
        # Verify gone
        get_result = handle_snapshots({"action": "get", "snapshot_id": snap_id}, storage)
        assert get_result["ok"] is False

    def test_delete_not_found(self, storage):
        result = handle_snapshots({"action": "delete", "snapshot_id": "sn_nope"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"


# ===========================================================================
# Diff — basic operations
# ===========================================================================

class TestDiffBasic:
    def test_no_changes(self, storage, base_dataset):
        """Diff of identical snapshots produces no rows."""
        r1 = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        r2 = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        result = handle_snapshots({
            "action": "diff",
            "a": r1["data"]["snapshot_id"],
            "b": r2["data"]["snapshot_id"],
        }, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 0

    def test_add_rows(self, storage, base_dataset):
        """New rows in b but not a should appear as ADD."""
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        storage.insert_row(base_dataset, "6", {"id": "6", "title": "Zeta", "score": 60})
        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        result = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
        }, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 1
        content = result["data"]["content"]
        lines = [l for l in content.split("\n") if l]
        # Header + 1 data row
        assert len(lines) == 2
        assert lines[0].startswith("op\tid\tchanged_fields")
        assert lines[1].startswith("ADD\t6\t")

    def test_del_rows(self, storage, base_dataset):
        """Rows in a but not b should appear as DEL."""
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        storage.delete_row(base_dataset, "3")
        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        result = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
        }, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 1
        content = result["data"]["content"]
        lines = [l for l in content.split("\n") if l]
        assert lines[1].startswith("DEL\t3\t")

    def test_mod_rows(self, storage, base_dataset):
        """Rows with changed hash should appear as MOD with changed_fields."""
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        storage.update_row(base_dataset, "2", {"id": "2", "title": "BetaUpdated", "score": 20})
        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        result = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
        }, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 1
        content = result["data"]["content"]
        lines = [l for l in content.split("\n") if l]
        data_row = lines[1]
        parts = data_row.split("\t")
        assert parts[0] == "MOD"
        assert parts[1] == "2"
        assert parts[2] == "title"  # only title changed, not score
        # The projected title should be the new value
        assert "BetaUpdated" in data_row

    def test_mixed_add_del_mod(self, storage, base_dataset):
        """Mixed operations: MOD + ADD + DEL in correct order."""
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        # MOD row 1
        storage.update_row(base_dataset, "1", {"id": "1", "title": "AlphaNew", "score": 10})
        # DEL row 5
        storage.delete_row(base_dataset, "5")
        # ADD row 6
        storage.insert_row(base_dataset, "6", {"id": "6", "title": "Zeta", "score": 60})

        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        result = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
        }, storage)
        assert result["ok"] is True
        assert result["data"]["row_count_returned"] == 3
        content = result["data"]["content"]
        lines = [l for l in content.split("\n") if l]
        # Order: MOD, ADD, DEL
        assert lines[1].startswith("MOD\t1\t")
        assert lines[2].startswith("ADD\t6\t")
        assert lines[3].startswith("DEL\t5\t")

    def test_changed_fields_alphabetical(self, storage, base_dataset):
        """changed_fields should be alphabetically sorted."""
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        storage.update_row(base_dataset, "1", {"id": "1", "title": "New", "score": 99})
        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        result = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
        }, storage)
        content = result["data"]["content"]
        lines = [l for l in content.split("\n") if l]
        parts = lines[1].split("\t")
        assert parts[2] == "score,title"  # alphabetical

    def test_del_row_values_from_snapshot_a(self, storage, base_dataset):
        """DEL rows should have values from snapshot a."""
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        storage.delete_row(base_dataset, "2")
        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        result = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
            "select": ["id", "title", "score"],
        }, storage)
        content = result["data"]["content"]
        lines = [l for l in content.split("\n") if l]
        # DEL row should contain original values: Beta, 20
        assert "Beta" in lines[1]
        assert "20" in lines[1]


# ===========================================================================
# Diff — select projection
# ===========================================================================

class TestDiffSelect:
    def test_select_subset(self, storage, base_dataset):
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        storage.insert_row(base_dataset, "6", {"id": "6", "title": "Zeta", "score": 60})
        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        result = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
            "select": ["id", "title"],
        }, storage)
        assert result["ok"] is True
        header = result["data"]["content"].split("\n")[0]
        assert header == "op\tid\tchanged_fields\tid\ttitle"
        # score should not appear in the data
        lines = [l for l in result["data"]["content"].split("\n") if l]
        # Each data line has 5 columns: op, id, changed_fields, id, title
        assert len(lines[1].split("\t")) == 5


# ===========================================================================
# Diff — budget and pagination
# ===========================================================================

class TestDiffBudget:
    @pytest.fixture
    def large_diff(self, storage):
        """Create a dataset, snapshot, add many rows, snapshot again."""
        rows = [{"id": str(i), "title": f"Row {i}", "score": i} for i in range(50)]
        ds_id = storage.seed_dataset(rows, dataset_id="ds_diffbig", primary_key="id")

        snap_a = handle_snapshots({"action": "create", "dataset_id": ds_id}, storage)

        # Add 200 new rows
        for i in range(50, 250):
            storage.insert_row(ds_id, str(i), {"id": str(i), "title": f"New row {i}", "score": i})

        snap_b = handle_snapshots({"action": "create", "dataset_id": ds_id}, storage)
        return snap_a["data"]["snapshot_id"], snap_b["data"]["snapshot_id"]

    def test_diff_budget_bound(self, storage, large_diff):
        snap_a, snap_b = large_diff
        budget = {"max_chars": 500, "reserve_chars": 50}
        result = handle_snapshots({
            "action": "diff", "a": snap_a, "b": snap_b,
            "budget": budget,
        }, storage)
        assert result["ok"] is True
        assert len(result["data"]["content"]) <= 500 - 50

    def test_diff_pagination_complete(self, storage, large_diff):
        """Concatenating all diff pages reproduces all 200 ADD rows."""
        snap_a, snap_b = large_diff
        budget = {"max_chars": 800, "reserve_chars": 100}
        all_data_lines: list[str] = []
        cursor = None
        total_rows = 0
        max_pages = 500

        for page in range(max_pages):
            args: dict = {"action": "diff", "a": snap_a, "b": snap_b, "budget": budget}
            if cursor:
                args["cursor"] = cursor
            result = handle_snapshots(args, storage)
            assert result["ok"] is True
            assert len(result["data"]["content"]) <= 800 - 100

            content = result["data"]["content"]
            lines = content.split("\n")

            # Collect data rows (skip header, skip trailing empty)
            data_lines = [l for l in lines[1:] if l]
            all_data_lines.extend(data_lines)
            total_rows += result["data"]["row_count_returned"]

            cursor = result["data"]["next_cursor"]
            if cursor is None:
                break

        assert total_rows == 200  # 200 ADDs
        assert len(all_data_lines) == 200

    def test_diff_each_page_within_budget(self, storage, large_diff):
        snap_a, snap_b = large_diff
        budget = {"max_chars": 600, "reserve_chars": 50}
        cursor = None
        max_pages = 500

        for _ in range(max_pages):
            args: dict = {"action": "diff", "a": snap_a, "b": snap_b, "budget": budget}
            if cursor:
                args["cursor"] = cursor
            result = handle_snapshots(args, storage)
            assert result["ok"] is True
            assert len(result["data"]["content"]) <= 600 - 50
            cursor = result["data"]["next_cursor"]
            if cursor is None:
                break

    def test_diff_no_cursor_when_all_fit(self, storage, base_dataset):
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        storage.insert_row(base_dataset, "6", {"id": "6", "title": "Zeta", "score": 60})
        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        result = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
            "budget": {"max_chars": 100000, "reserve_chars": 0},
        }, storage)
        assert result["ok"] is True
        assert result["data"]["next_cursor"] is None


# ===========================================================================
# Diff — cursor
# ===========================================================================

class TestDiffCursor:
    def test_cursor_rejects_tampered(self, storage, base_dataset):
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        for i in range(20):
            storage.insert_row(base_dataset, str(100 + i),
                               {"id": str(100 + i), "title": f"New {i}", "score": i})
        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        result = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
            "budget": {"max_chars": 300, "reserve_chars": 50},
        }, storage)
        cursor = result["data"]["next_cursor"]
        assert cursor is not None

        # Tamper with the payload part (before the dot) to reliably break HMAC
        parts = cursor.split(".")
        payload_tampered = parts[0][:5] + "XXXX" + parts[0][9:]
        tampered = payload_tampered + "." + parts[1]
        result2 = handle_snapshots({"action": "diff", "cursor": tampered}, storage)
        assert result2["ok"] is False
        assert result2["error"]["code"] == "BAD_CURSOR"

    def test_cursor_continues_from_offset(self, storage, base_dataset):
        """Cursor should continue from the correct offset."""
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        for i in range(10):
            storage.insert_row(base_dataset, str(100 + i),
                               {"id": str(100 + i), "title": f"New {i}", "score": i})
        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        # Get first page with tiny budget
        result1 = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
            "budget": {"max_chars": 200, "reserve_chars": 20},
        }, storage)
        page1_rows = result1["data"]["row_count_returned"]
        assert page1_rows > 0
        cursor = result1["data"]["next_cursor"]
        assert cursor is not None

        # Get second page via cursor
        result2 = handle_snapshots({"action": "diff", "cursor": cursor}, storage)
        assert result2["ok"] is True
        page2_rows = result2["data"]["row_count_returned"]
        assert page2_rows > 0

        # Total should be 10
        total = page1_rows + page2_rows
        remaining_cursor = result2["data"]["next_cursor"]
        while remaining_cursor:
            r = handle_snapshots({"action": "diff", "cursor": remaining_cursor}, storage)
            total += r["data"]["row_count_returned"]
            remaining_cursor = r["data"]["next_cursor"]
        assert total == 10


# ===========================================================================
# Diff — error handling
# ===========================================================================

class TestDiffErrors:
    def test_missing_a_or_b(self, storage):
        result = handle_snapshots({"action": "diff", "a": "sn_x"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"

    def test_a_not_found(self, storage, base_dataset):
        snap = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        result = handle_snapshots({
            "action": "diff", "a": "sn_nope", "b": snap["data"]["snapshot_id"],
        }, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"

    def test_b_not_found(self, storage, base_dataset):
        snap = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        result = handle_snapshots({
            "action": "diff", "a": snap["data"]["snapshot_id"], "b": "sn_nope",
        }, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"

    def test_unknown_action(self, storage):
        result = handle_snapshots({"action": "bogus"}, storage)
        assert result["ok"] is False
        assert result["error"]["code"] == "BAD_REQUEST"


# ===========================================================================
# Content type and format
# ===========================================================================

class TestDiffFormat:
    def test_content_type_tsv(self, storage, base_dataset):
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        storage.insert_row(base_dataset, "6", {"id": "6", "title": "Zeta", "score": 60})
        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        result = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
        }, storage)
        assert result["data"]["content_type"] == "text/tab-separated-values"

    def test_next_suggested_call(self, storage, base_dataset):
        snap_a = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)
        for i in range(30):
            storage.insert_row(base_dataset, str(100 + i),
                               {"id": str(100 + i), "title": f"New {i}", "score": i})
        snap_b = handle_snapshots({"action": "create", "dataset_id": base_dataset}, storage)

        result = handle_snapshots({
            "action": "diff",
            "a": snap_a["data"]["snapshot_id"],
            "b": snap_b["data"]["snapshot_id"],
            "budget": {"max_chars": 300, "reserve_chars": 50},
        }, storage)
        assert result["data"]["next_cursor"] is not None
        suggested = result["data"]["next_suggested_call"]
        assert suggested is not None
        assert suggested["tool"] == "snapshots"
        assert "cursor" in suggested["args"]
