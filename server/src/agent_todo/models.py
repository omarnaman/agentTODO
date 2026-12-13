"""Request/response schemas and status normalization."""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

STATUSES = ("todo", "in_progress", "blocked", "done")
STATUS_LABELS = {"todo": "To do", "in_progress": "In progress", "blocked": "Blocked", "done": "Done"}
_STATUS_ALIASES = {
    "todo": "todo",
    "to_do": "todo",
    "open": "todo",
    "pending": "todo",
    "not_started": "todo",
    "in_progress": "in_progress",
    "inprogress": "in_progress",
    "doing": "in_progress",
    "started": "in_progress",
    "wip": "in_progress",
    "active": "in_progress",
    "blocked": "blocked",
    "on_hold": "blocked",
    "waiting": "blocked",
    "done": "done",
    "complete": "done",
    "completed": "done",
    "finished": "done",
    "closed": "done",
}


def normalize_status(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("status must be a string")  # noqa: TRY004 (pydantic needs ValueError)
    key = re.sub(r"[\s\-_]+", "_", value.strip().lower())
    if key in _STATUS_ALIASES:
        return _STATUS_ALIASES[key]
    raise ValueError(
        f"unknown status '{value}'. Use one of: todo, in_progress, blocked, done "
        "(labels 'To do', 'In progress', 'Blocked', 'Done' are accepted too)"
    )


Status = Annotated[Literal["todo", "in_progress", "blocked", "done"], BeforeValidator(normalize_status)]

TaskText = Annotated[str, Field(min_length=1, max_length=2000)]
ShortText = Annotated[str, Field(max_length=200)]
LongText = Annotated[str, Field(max_length=20000)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskIn(_Strict):
    task: TaskText
    status: Status = "todo"
    owner: ShortText = ""
    area: ShortText = ""
    notes: LongText = ""


class Placement(_Strict):
    """Where to put new or moved tasks. At most one field; default is the end."""

    position: int | None = Field(default=None, ge=0, description="0-based index")
    before: int | None = Field(default=None, description="task num to insert before")
    after: int | None = Field(default=None, description="task num to insert after")

    @model_validator(mode="after")
    def _one(self) -> Placement:
        if sum(v is not None for v in (self.position, self.before, self.after)) > 1:
            raise ValueError("give at most one of position, before, after")
        return self


class ListCreate(_Strict):
    title: Annotated[str, Field(min_length=1, max_length=500)]
    description: LongText = ""
    id: str | None = Field(default=None, description="optional three-word id; generated when omitted")
    tasks: list[TaskIn] = Field(default_factory=list)
    actor: str | None = None


class ListPatch(_Strict):
    title: Annotated[str, Field(min_length=1, max_length=500)] | None = None
    description: LongText | None = None
    actor: str | None = None


class TaskPatch(_Strict):
    task: TaskText | None = None
    status: Status | None = None
    owner: ShortText | None = None
    area: ShortText | None = None
    notes: LongText | None = None
    notes_append: Annotated[str, Field(min_length=1, max_length=5000)] | None = Field(
        default=None, description="text appended to notes as a timestamped line; safe for concurrent writers"
    )
    expected_version: int | None = Field(default=None, description="task version you last read; 409 if stale")
    actor: str | None = None

    @model_validator(mode="after")
    def _not_both_notes(self) -> TaskPatch:
        if self.notes is not None and self.notes_append is not None:
            raise ValueError("give notes (replace) or notes_append (append), not both")
        return self


class TasksAdd(Placement):
    tasks: list[TaskIn] = Field(min_length=1)
    actor: str | None = None


class MoveIn(Placement):
    actor: str | None = None

    @model_validator(mode="after")
    def _some(self) -> MoveIn:
        if self.position is None and self.before is None and self.after is None:
            raise ValueError("give one of position, before, after")
        return self


class OpAdd(TaskIn, Placement):
    op: Literal["add"]


class OpUpdate(TaskPatch):
    op: Literal["update"]
    num: int
    actor: None = None


class OpDelete(_Strict):
    op: Literal["delete"]
    num: int


class OpMove(MoveIn):
    op: Literal["move"]
    num: int
    actor: None = None


BatchOp = Annotated[OpAdd | OpUpdate | OpDelete | OpMove, Field(discriminator="op")]


class BatchIn(_Strict):
    ops: list[BatchOp] = Field(min_length=1, max_length=500)
    expected_list_version: int | None = None
    actor: str | None = None
