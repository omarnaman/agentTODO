"""One error type with an envelope designed for LLM self-correction."""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        hint: str | None = None,
        current: Any = None,
        **extra: Any,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.hint = hint
        self.current = current
        self.extra = extra

    def body(self) -> dict[str, Any]:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            err["hint"] = self.hint
        if self.current is not None:
            err["current"] = self.current
        err.update(self.extra)
        return {"error": err}


def not_found_list(list_id: str) -> AppError:
    return AppError(
        404,
        "list_not_found",
        f"No list with id '{list_id}'",
        hint="List ids are three lowercase words joined by hyphens, e.g. 'amber-falcon-river'. "
        "Check the spelling, or create a list with POST /api/lists.",
    )


def not_found_task(list_id: str, num: int) -> AppError:
    return AppError(
        404,
        "task_not_found",
        f"List '{list_id}' has no task #{num}",
        hint=f"Fetch GET /api/lists/{list_id} to see the current task numbers.",
    )
