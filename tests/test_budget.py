"""Tests for budget.py — TSV compiler respects max_chars, max_rows, max_cells."""

import pytest

from context_shaper.budget import compile_tsv, parse_select_expr
from context_shaper.schemas import Budget


def _make_columns(fields: list[str]) -> list[dict]:
    sf = set(fields)
    return [parse_select_expr(f, sf) for f in fields]


def _make_rows(n: int, fields: list[str], body_len: int = 10) -> list[dict]:
    rows = []
    for i in range(n):
        row = {}
        for f in fields:
            if f == "body":
                row[f] = "x" * body_len
            else:
                row[f] = f"{f}_{i}"
        rows.append(row)
    return rows


class TestBudgetMaxChars:
    def test_small_budget(self):
        cols = _make_columns(["id", "title"])
        rows = _make_rows(100, ["id", "title"])
        budget = Budget(max_chars=100, reserve_chars=0)
        content, count = compile_tsv(rows, cols, budget)
        assert len(content) <= 100
        assert count < 100  # can't fit all rows in 100 chars

    def test_medium_budget(self):
        cols = _make_columns(["id", "title", "body"])
        rows = _make_rows(200, ["id", "title", "body"], body_len=50)
        budget = Budget(max_chars=1000, reserve_chars=0)
        content, count = compile_tsv(rows, cols, budget)
        assert len(content) <= 1000

    def test_default_budget(self):
        cols = _make_columns(["id", "title", "body"])
        rows = _make_rows(500, ["id", "title", "body"], body_len=100)
        budget = Budget()  # 12000 max, 800 reserve
        content, count = compile_tsv(rows, cols, budget)
        assert len(content) <= budget.effective_chars

    def test_various_budgets(self):
        """len(content) <= max_chars for budgets 100, 1000, 12000."""
        cols = _make_columns(["id", "val"])
        rows = _make_rows(500, ["id", "val"])
        for max_c in [100, 1000, 12000]:
            budget = Budget(max_chars=max_c, reserve_chars=0)
            content, _ = compile_tsv(rows, cols, budget)
            assert len(content) <= max_c, f"Failed for max_chars={max_c}: got {len(content)}"


class TestBudgetReserve:
    def test_reserve_chars_subtracted(self):
        cols = _make_columns(["id"])
        rows = _make_rows(500, ["id"])
        budget = Budget(max_chars=500, reserve_chars=200)
        content, _ = compile_tsv(rows, cols, budget)
        # effective = 300
        assert len(content) <= 300


class TestBudgetMaxRows:
    def test_max_rows_cap(self):
        cols = _make_columns(["id"])
        rows = _make_rows(500, ["id"])
        budget = Budget(max_chars=100000, reserve_chars=0, max_rows=50)
        content, count = compile_tsv(rows, cols, budget)
        assert count <= 50


class TestBudgetMaxCells:
    def test_max_cells_cap(self):
        # 50 columns x 100 rows = 5000 cells, cap at 4000
        fields = [f"col{i}" for i in range(50)]
        cols = _make_columns(fields)
        rows = _make_rows(100, fields)
        budget = Budget(max_chars=1_000_000, reserve_chars=0, max_rows=1000, max_cells=4000)
        content, count = compile_tsv(rows, cols, budget)
        assert count * 50 <= 4000


class TestBudgetEdgeCases:
    def test_empty_dataset(self):
        cols = _make_columns(["id", "title"])
        budget = Budget(max_chars=1000, reserve_chars=0)
        content, count = compile_tsv([], cols, budget)
        assert count == 0
        # Should still have the header
        assert "id\ttitle\n" == content

    def test_empty_dataset_no_header(self):
        cols = _make_columns(["id"])
        budget = Budget(max_chars=1000, reserve_chars=0)
        content, count = compile_tsv([], cols, budget, include_header=False)
        assert count == 0
        assert content == ""

    def test_single_oversized_row(self):
        """A single row whose content exceeds budget — 0 data rows returned."""
        cols = _make_columns(["body"])
        rows = [{"body": "x" * 10000}]
        budget = Budget(max_chars=100, reserve_chars=0)
        content, count = compile_tsv(rows, cols, budget)
        assert len(content) <= 100
        # The header takes some chars, then the row doesn't fit
        assert count == 0

    def test_exact_fit(self):
        """Rows that exactly fill the budget are included."""
        cols = _make_columns(["v"])
        # Each row "XX\n" = 3 chars; header "v\n" = 2 chars
        # Budget = 2 + 3*N should fit exactly N rows
        n = 10
        budget_chars = 2 + 3 * n  # 32 chars
        rows = [{"v": "XX"} for _ in range(n + 5)]
        budget = Budget(max_chars=budget_chars, reserve_chars=0, max_rows=1000)
        content, count = compile_tsv(rows, cols, budget)
        assert count == n
        assert len(content) <= budget_chars


class TestSelectTransforms:
    def test_truncate(self):
        cols = [parse_select_expr("body:truncate(5)", {"body"})]
        rows = [{"body": "hello world"}]
        budget = Budget(max_chars=1000, reserve_chars=0)
        content, _ = compile_tsv(rows, cols, budget)
        lines = content.strip().split("\n")
        assert lines[1] == "hello"  # truncated to 5

    def test_lower(self):
        cols = [parse_select_expr("name:lower()", {"name"})]
        rows = [{"name": "HELLO"}]
        budget = Budget(max_chars=1000, reserve_chars=0)
        content, _ = compile_tsv(rows, cols, budget)
        lines = content.strip().split("\n")
        assert lines[1] == "hello"

    def test_upper(self):
        cols = [parse_select_expr("name:upper()", {"name"})]
        rows = [{"name": "hello"}]
        budget = Budget(max_chars=1000, reserve_chars=0)
        content, _ = compile_tsv(rows, cols, budget)
        lines = content.strip().split("\n")
        assert lines[1] == "HELLO"

    def test_len(self):
        cols = [parse_select_expr("name:len()", {"name"})]
        rows = [{"name": "hello"}]
        budget = Budget(max_chars=1000, reserve_chars=0)
        content, _ = compile_tsv(rows, cols, budget)
        lines = content.strip().split("\n")
        assert lines[1] == "5"
