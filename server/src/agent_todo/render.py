"""Markdown and CSV renderings, and CSV import parsing."""

from __future__ import annotations

import csv
import io
from typing import Any

from .models import STATUS_LABELS, STATUSES, TaskIn

CSV_HEADER = ["Task", "Status", "Owner", "Area", "Notes"]


def _cell(text: str) -> str:
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\r\n", "\n").replace("\n", "<br>")


def progress_line(counts: dict[str, int]) -> str:
    return (
        f"{counts['done']}/{counts['total']} done, {counts['in_progress']} in progress, "
        f"{counts['blocked']} blocked, {counts['todo']} to do"
    )


def filter_tasks(tasks: list[dict], status: str = "", owner: str = "", area: str = "") -> list[dict]:
    wanted = {s.strip() for s in status.split(",") if s.strip()} if status else set()
    out = []
    for t in tasks:
        if wanted and t["status"] not in wanted:
            continue
        if owner and t["owner"].lower() != owner.lower():
            continue
        if area and t["area"].lower() != area.lower():
            continue
        out.append(t)
    return out


def _table(tasks: list[dict], compact: bool) -> list[str]:
    if compact:
        lines = ["| # | Task | Status | Owner | Area |", "|---|------|--------|-------|------|"]
    else:
        lines = ["| # | Task | Status | Owner | Area | Notes |", "|---|------|--------|-------|------|-------|"]
    for t in tasks:
        cells = [str(t["num"]), _cell(t["task"]), STATUS_LABELS[t["status"]], _cell(t["owner"]), _cell(t["area"])]
        if not compact:
            cells.append(_cell(t["notes"]))
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def to_markdown(
    data: dict[str, Any], *, tasks: list[dict] | None = None, compact: bool = False, group: str = "",
    urls: dict[str, str] | None = None,
) -> str:
    tasks = data["tasks"] if tasks is None else tasks
    head = [
        f"# {data['title']}",
        "",
        f"id: {data['id']} | version: {data['version']} | updated: {data['updated_at']}"
        + (" | ARCHIVED" if data.get("archived") else ""),
        f"progress: {progress_line(data['counts'])}",
    ]
    if urls:
        head.append(f"web: {urls['html']} | api: {urls['api']}")
    if data.get("description"):
        head += ["", data["description"]]
    head.append("")
    if not tasks:
        return "\n".join(head + ["_No tasks._", ""])
    body: list[str] = []
    if group == "area":
        areas: dict[str, list[dict]] = {}
        for t in tasks:
            areas.setdefault(t["area"] or "(no area)", []).append(t)
        for area, items in areas.items():
            body += [f"## {area}", ""] + _table(items, compact) + [""]
    elif group == "status":
        for s in STATUSES:
            items = [t for t in tasks if t["status"] == s]
            if items:
                body += [f"## {STATUS_LABELS[s]}", ""] + _table(items, compact) + [""]
    else:
        body = _table(tasks, compact) + [""]
    return "\n".join(head + body)


def to_csv(tasks: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["#", *CSV_HEADER])
    for t in tasks:
        w.writerow([t["num"], t["task"], STATUS_LABELS[t["status"]], t["owner"], t["area"], t["notes"]])
    return buf.getvalue()


def parse_csv(text: str) -> list[TaskIn]:
    """Parse a CSV with a header row containing at least ``Task`` (case-insensitive).

    Recognised columns: Task, Status, Owner, Area, Notes. Others (such as ``#``) are ignored.
    """
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise ValueError("CSV is empty")
    cols = {name.strip().lower(): name for name in reader.fieldnames if name}
    if "task" not in cols:
        raise ValueError(f"CSV needs a 'Task' column; header was {reader.fieldnames}")
    tasks = []
    for row in reader:
        task = (row.get(cols["task"]) or "").strip()
        if not task:
            continue
        fields = {"task": task}
        for f in ("status", "owner", "area", "notes"):
            if f in cols and (val := (row.get(cols[f]) or "").strip()):
                fields[f] = val
        tasks.append(TaskIn(**fields))
    return tasks
