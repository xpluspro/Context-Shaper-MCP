"""Envelope schemas, budget defaults, and shared types."""

from __future__ import annotations

import dataclasses
from typing import Any


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------

DEFAULT_MAX_CHARS = 12_000
DEFAULT_RESERVE_CHARS = 800
DEFAULT_MAX_ROWS = 200
DEFAULT_MAX_CELLS = 4_000


@dataclasses.dataclass(frozen=True)
class Budget:
    max_chars: int = DEFAULT_MAX_CHARS
    max_rows: int = DEFAULT_MAX_ROWS
    max_cells: int = DEFAULT_MAX_CELLS
    reserve_chars: int = DEFAULT_RESERVE_CHARS

    @property
    def effective_chars(self) -> int:
        return self.max_chars - self.reserve_chars

    @classmethod
    def from_dict(cls, d: dict | None) -> Budget:
        if not d:
            return cls()
        return cls(
            max_chars=d.get("max_chars", DEFAULT_MAX_CHARS),
            max_rows=d.get("max_rows", DEFAULT_MAX_ROWS),
            max_cells=d.get("max_cells", DEFAULT_MAX_CELLS),
            reserve_chars=d.get("reserve_chars", DEFAULT_RESERVE_CHARS),
        )

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


# ---------------------------------------------------------------------------
# Envelope helpers
# ---------------------------------------------------------------------------

def success(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": data}


def error(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    # Truncate message to prevent oversized error responses
    if len(message) > 200:
        message = message[:200] + "..."
    return {
        "ok": False,
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
        },
    }


# Error code constants
BAD_REQUEST = "BAD_REQUEST"
TOO_LARGE = "TOO_LARGE"
BAD_CURSOR = "BAD_CURSOR"
BAD_DSL = "BAD_DSL"
NOT_FOUND = "NOT_FOUND"
INTERNAL = "INTERNAL"
