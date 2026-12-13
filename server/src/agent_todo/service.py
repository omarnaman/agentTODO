"""All business logic and SQL. REST, web UI and import all go through here.

Every mutation runs in one transaction that first locks the list row
(``SELECT ... FOR UPDATE``). That serializes writers per list, so position math,
task numbering and the list version are race-free. The list version is bumped
once per transaction that changed something, and every change is written to the
activity log in the same transaction.
"""

from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncCursor, sql
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from . import wordids
from .errors import AppError, not_found_list, not_found_task
from .models import (
    STATUS_LABELS,
    STATUSES,
    BatchIn,
    ListCreate,
    ListPatch,
    OpAdd,
    OpDelete,
    OpMove,
    OpUpdate,
    Placement,
    TaskIn,
    TaskPatch,
)

TASK_FIELDS = ("task", "status", "owner", "area", "notes")
NOTIFY_CHANNEL = "agent_todo_events"
REPEATABLE_READ = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
ID_ATTEMPTS = 10


@dataclass(frozen=True)
class Actor:
    name: str = "anonymous"
    ip: str | None = None

    @classmethod
    def make(cls, name: str | None, ip: str | None) -> Actor:
        clean = (name or "").strip()[:100] or "anonymous"
        try:
            ip = str(ipaddress.ip_address(ip)) if ip else None
        except ValueError:
            ip = None
        return cls(clean, ip)


# ---------------------------------------------------------------- serialization


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z") if dt else None


def task_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "num": row["num"],
        "position": row["position"],
        "task": row["task"],
        "status": row["status"],
        "status_label": STATUS_LABELS[row["status"]],
        "owner": row["owner"],
        "area": row["area"],
        "notes": row["notes"],
        "version": row["version"],
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
        "updated_by": row["updated_by"],
    }


def _counts(tasks: list[dict[str, Any]]) -> dict[str, int]:
    counts = {s: 0 for s in STATUSES}
    for t in tasks:
        counts[t["status"]] += 1
    counts["total"] = len(tasks)
    return counts


def list_out(row: dict[str, Any], tasks: list[dict[str, Any]]) -> dict[str, Any]:
    out_tasks = [task_out(t) for t in tasks]
    return {
        "id": row["id"],
        "title": row["title"],
        "description": row["description"],
        "version": row["version"],
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
        "created_by": row["created_by"],
        "archived": row["archived_at"] is not None,
        "counts": _counts(out_tasks),
        "tasks": out_tasks,
    }


async def notify(cur: AsyncCursor, list_id: str, version: int, kind: str = "change") -> None:
    """Queue a notification; Postgres delivers it to listeners only if the transaction commits."""
    await cur.execute(
        "SELECT pg_notify(%s, %s)",
        (NOTIFY_CHANNEL, json.dumps({"list_id": list_id, "version": version, "kind": kind})),
    )


def activity_out(r: dict[str, Any]) -> dict[str, Any]:
    return {"id": r["id"], "at": _iso(r["at"]), "actor": r["actor"], "action": r["action"],
            "task_num": r["task_num"], "changes": r["changes"], "list_version": r["list_version"]}


def list_meta(row: dict[str, Any], counts: dict[str, int]) -> dict[str, Any]:
    return {
        "id": row["id"], "title": row["title"], "description": row["description"], "version": row["version"],
        "created_at": _iso(row["created_at"]), "updated_at": _iso(row["updated_at"]),
        "created_by": row["created_by"], "archived": row["archived_at"] is not None, "counts": counts,
    }


# ---------------------------------------------------------------- transaction helper


class ListTx:
    """Mutations on one locked list inside one transaction."""

    def __init__(self, cur: AsyncCursor, row: dict[str, Any], actor: Actor, max_tasks: int, *, creating=False):
        self.cur = cur
        self.row = row
        self.actor = actor
        self.max_tasks = max_tasks
        self.creating = creating
        self.new_version = row["version"] if creating else row["version"] + 1
        self.changed = creating

    @property
    def list_id(self) -> str:
        return self.row["id"]

    async def log(self, action: str, task_num: int | None = None, changes: dict | None = None) -> None:
        self.changed = True
        await self.cur.execute(
            "INSERT INTO activity (list_id, task_num, actor, client_ip, action, changes, list_version)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (self.list_id, task_num, self.actor.name, self.actor.ip, action, Jsonb(changes or {}),
             self.new_version),
        )

    async def order(self) -> list[int]:
        await self.cur.execute("SELECT num FROM tasks WHERE list_id = %s ORDER BY position", (self.list_id,))
        return [r["num"] for r in await self.cur.fetchall()]

    async def write_order(self, nums: list[int]) -> None:
        await self.cur.execute(
            "UPDATE tasks SET position = d.pos FROM unnest(%s::int[], %s::int[]) AS d(num, pos)"
            " WHERE tasks.list_id = %s AND tasks.num = d.num AND tasks.position <> d.pos",
            (nums, list(range(len(nums))), self.list_id),
        )

    def _index(self, order: list[int], where: Placement) -> int:
        if where.position is not None:
            return min(where.position, len(order))
        anchor = where.before if where.before is not None else where.after
        if anchor is None:
            return len(order)
        if anchor not in order:
            raise AppError(
                422, "bad_anchor", f"Task #{anchor} is not in list '{self.list_id}' (or is the task being moved)",
                hint="Use a task num from the current list for before/after, or use position.",
            )
        idx = order.index(anchor)
        return idx if where.before is not None else idx + 1

    async def _task(self, num: int) -> dict[str, Any]:
        await self.cur.execute("SELECT * FROM tasks WHERE list_id = %s AND num = %s", (self.list_id, num))
        row = await self.cur.fetchone()
        if row is None:
            raise not_found_task(self.list_id, num)
        return row

    async def add(self, tasks: list[TaskIn], where: Placement) -> list[int]:
        order = await self.order()
        if len(order) + len(tasks) > self.max_tasks:
            raise AppError(
                422, "too_many_tasks", f"A list holds at most {self.max_tasks} tasks",
                hint="Delete finished tasks or start a new list.",
            )
        idx = self._index(order, where)
        await self.cur.execute("SELECT next_task_num FROM lists WHERE id = %s", (self.list_id,))
        first = (await self.cur.fetchone())["next_task_num"]
        nums = list(range(first, first + len(tasks)))
        for i, (num, t) in enumerate(zip(nums, tasks, strict=True)):
            await self.cur.execute(
                "INSERT INTO tasks (list_id, num, position, task, status, owner, area, notes, updated_by)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (self.list_id, num, -1 - i, t.task, t.status, t.owner, t.area, t.notes, self.actor.name),
            )
            await self.log("task.add", num, {f: getattr(t, f) for f in TASK_FIELDS if getattr(t, f)})
        await self.cur.execute(
            "UPDATE lists SET next_task_num = %s WHERE id = %s", (first + len(tasks), self.list_id)
        )
        await self.write_order(order[:idx] + nums + order[idx:])
        return nums

    async def update(self, num: int, patch: TaskPatch) -> dict[str, Any]:
        current = await self._task(num)
        if patch.expected_version is not None and patch.expected_version != current["version"]:
            raise AppError(
                409, "task_version_conflict",
                f"Task #{num} is at version {current['version']}, not {patch.expected_version}",
                hint="Someone changed this task since you read it. Re-read it, merge, and retry.",
                current=task_out(current),
            )
        new: dict[str, Any] = {f: getattr(patch, f) for f in TASK_FIELDS if getattr(patch, f) is not None}
        if patch.notes_append is not None:
            stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M")
            line = f"[{stamp} {self.actor.name}] {patch.notes_append}"
            new["notes"] = f"{current['notes']}\n{line}" if current["notes"] else line
            if len(new["notes"]) > 20000:
                raise AppError(422, "notes_too_long", "Notes would exceed 20000 characters",
                               hint="Replace notes with a summary using the notes field.")
        changes = {f: [current[f], v] for f, v in new.items() if current[f] != v}
        if not changes:
            return current
        assignments = sql.SQL(", ").join(
            sql.SQL("{} = {}").format(sql.Identifier(f), sql.Placeholder(f)) for f in changes
        )
        await self.cur.execute(
            sql.SQL(
                "UPDATE tasks SET {}, version = version + 1, updated_at = now(), updated_by = %(actor)s"
                " WHERE list_id = %(list_id)s AND num = %(num)s RETURNING *"
            ).format(assignments),
            {**{f: v[1] for f, v in changes.items()}, "actor": self.actor.name, "list_id": self.list_id,
             "num": num},
        )
        row = await self.cur.fetchone()
        await self.log("task.update", num, changes)
        return row

    async def delete(self, num: int) -> None:
        current = await self._task(num)
        await self.cur.execute("DELETE FROM tasks WHERE list_id = %s AND num = %s", (self.list_id, num))
        await self.write_order([n for n in await self.order()])
        await self.log("task.delete", num, {f: current[f] for f in TASK_FIELDS if current[f]})

    async def move(self, num: int, where: Placement) -> None:
        await self._task(num)
        order = await self.order()
        old_idx = order.index(num)
        rest = [n for n in order if n != num]
        idx = self._index(rest, where)
        if idx == old_idx:
            return
        await self.write_order(rest[:idx] + [num] + rest[idx:])
        await self.log("task.move", num, {"position": [old_idx, idx]})

    async def finish(self) -> int:
        if self.creating or not self.changed:
            return self.row["version"]
        await self.cur.execute(
            "UPDATE lists SET version = %s, updated_at = now() WHERE id = %s", (self.new_version, self.list_id)
        )
        await notify(self.cur, self.list_id, self.new_version)
        return self.new_version


# ---------------------------------------------------------------- service


class TodoService:
    def __init__(self, pool: AsyncConnectionPool, max_tasks: int = 1000) -> None:
        self.pool = pool
        self.max_tasks = max_tasks

    async def _lock(
        self, cur: AsyncCursor, list_id: str, expected_version: int | None, *, allow_archived: bool = False
    ) -> dict[str, Any]:
        await cur.execute("SELECT * FROM lists WHERE id = %s FOR UPDATE", (list_id,))
        row = await cur.fetchone()
        if row is None:
            raise not_found_list(list_id)
        if row["archived_at"] is not None and not allow_archived:
            raise AppError(
                409, "list_archived", f"List '{list_id}' is archived",
                hint=f"Restore it first with POST /api/lists/{list_id}/restore.",
            )
        if expected_version is not None and expected_version != row["version"]:
            raise AppError(
                409, "version_conflict",
                f"List '{list_id}' is at version {row['version']}, not {expected_version}",
                hint="The list changed since you read it. Re-fetch it, re-apply your change, and retry.",
                current_version=row["version"],
            )
        return row

    async def _read(self, cur: AsyncCursor, list_id: str) -> dict[str, Any]:
        await cur.execute("SELECT * FROM lists WHERE id = %s", (list_id,))
        row = await cur.fetchone()
        if row is None:
            raise not_found_list(list_id)
        await cur.execute("SELECT * FROM tasks WHERE list_id = %s ORDER BY position", (list_id,))
        return list_out(row, await cur.fetchall())

    # -- reads

    async def get_list(self, list_id: str) -> dict[str, Any]:
        async with self.pool.connection() as conn, conn.cursor() as cur:
            return await self._read(cur, list_id)

    async def get_version(self, list_id: str) -> int | None:
        async with self.pool.connection() as conn:
            row = await (await conn.execute("SELECT version FROM lists WHERE id = %s", (list_id,))).fetchone()
            return row["version"] if row else None

    async def get_task(self, list_id: str, num: int) -> dict[str, Any]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM tasks WHERE list_id = %s AND num = %s", (list_id, num))
            row = await cur.fetchone()
            if row is None:
                if await self.get_version(list_id) is None:
                    raise not_found_list(list_id)
                raise not_found_task(list_id, num)
            return task_out(row)

    async def list_lists(
        self, q: str = "", include_archived: bool = False, limit: int = 50, only_id: str | None = None
    ) -> list[dict]:
        query = """
            SELECT l.id, l.title, l.version, l.updated_at, l.created_at, l.archived_at IS NOT NULL AS archived,
                   count(t.num) AS total,
                   count(t.num) FILTER (WHERE t.status = 'todo') AS todo,
                   count(t.num) FILTER (WHERE t.status = 'in_progress') AS in_progress,
                   count(t.num) FILTER (WHERE t.status = 'blocked') AS blocked,
                   count(t.num) FILTER (WHERE t.status = 'done') AS done
            FROM lists l LEFT JOIN tasks t ON t.list_id = l.id
            WHERE (%(all)s OR l.archived_at IS NULL)
              AND (%(only)s::text IS NULL OR l.id = %(only)s)
              AND (%(q)s = '' OR l.title ILIKE %(like)s OR l.id ILIKE %(like)s OR l.description ILIKE %(like)s)
            GROUP BY l.id ORDER BY l.updated_at DESC LIMIT %(limit)s
        """
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        async with self.pool.connection() as conn:
            cur = await conn.execute(query, {"all": include_archived, "q": q, "like": like, "limit": limit, "only": only_id})
            rows = await cur.fetchall()
        return [
            {
                "id": r["id"], "title": r["title"], "version": r["version"], "archived": r["archived"],
                "created_at": _iso(r["created_at"]), "updated_at": _iso(r["updated_at"]),
                "counts": {s: r[s] for s in (*STATUSES, "total")},
            }
            for r in rows
        ]

    async def get_activity(self, list_id: str, since_id: int | None = None, limit: int = 100) -> list[dict]:
        async with self.pool.connection() as conn:
            if await self.get_version(list_id) is None:
                raise not_found_list(list_id)
            cur = await conn.execute(
                "SELECT * FROM activity WHERE list_id = %s AND (%s::bigint IS NULL OR id > %s)"
                " ORDER BY id DESC LIMIT %s",
                (list_id, since_id, since_id, limit),
            )
            return [activity_out(r) for r in await cur.fetchall()]

    # -- events

    MAX_DELTA_VERSIONS = 500

    async def snapshot_event(self, list_id: str) -> dict[str, Any]:
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(REPEATABLE_READ)
            data = await self._read(cur, list_id)
        return {"type": "snapshot", "list_id": list_id, "version": data["version"], "list": data}

    async def change_event(self, list_id: str, from_version: int) -> dict[str, Any] | None:
        """Everything that changed in a list after ``from_version``, read in one consistent view.

        Returns None when nothing changed, a ``list_deleted`` event when the list is gone, and a
        snapshot when the gap is too large for a delta. A change event carries full rows of the
        created or changed tasks, the numbers of deleted ones, the complete task order, the list's
        metadata with counts, and the activity entries, so a client can apply it without a fetch.
        Applying an event that overlaps what a client already has is harmless.
        """
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(REPEATABLE_READ)
            await cur.execute("SELECT * FROM lists WHERE id = %s", (list_id,))
            row = await cur.fetchone()
            if row is None:
                return {"type": "list_deleted", "list_id": list_id}
            if row["version"] <= from_version:
                return None
            if row["version"] - from_version > self.MAX_DELTA_VERSIONS:
                data = await self._read(cur, list_id)
                return {"type": "snapshot", "list_id": list_id, "version": data["version"], "list": data}
            await cur.execute(
                "SELECT * FROM activity WHERE list_id = %s AND list_version > %s ORDER BY id",
                (list_id, from_version),
            )
            acts = await cur.fetchall()
            touched = sorted({a["task_num"] for a in acts if a["task_num"] is not None})
            await cur.execute(
                "SELECT * FROM tasks WHERE list_id = %s AND num = ANY(%s) ORDER BY position",
                (list_id, touched),
            )
            changed = await cur.fetchall()
            await cur.execute(
                "SELECT num, status FROM tasks WHERE list_id = %s ORDER BY position", (list_id,)
            )
            all_tasks = await cur.fetchall()
        present = {t["num"] for t in all_tasks}
        return {
            "type": "change",
            "list_id": list_id,
            "from_version": from_version,
            "version": row["version"],
            "list": list_meta(row, _counts(all_tasks)),
            "tasks": [task_out(t) for t in changed],
            "deleted": [n for n in touched if n not in present],
            "order": [t["num"] for t in all_tasks],
            "activity": [activity_out(a) for a in acts],
        }

    async def list_summary(self, list_id: str) -> dict[str, Any] | None:
        for item in await self.list_lists(include_archived=True, limit=1, only_id=list_id):
            return item
        return None

    # -- list writes

    async def create_list(self, body: ListCreate, actor: Actor) -> dict[str, Any]:
        if body.id is not None:
            wanted = wordids.normalize(body.id)
            if not wordids.is_well_formed(wanted):
                raise AppError(
                    422, "bad_list_id", f"'{body.id}' is not a valid list id",
                    hint="Use three lowercase words joined by hyphens, e.g. 'amber-falcon-river', or omit id.",
                )
            candidates = [wanted]
        else:
            candidates = [wordids.generate() for _ in range(ID_ATTEMPTS)]
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            row = None
            for cand in candidates:
                await cur.execute(
                    "INSERT INTO lists (id, title, description, created_by) VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT (id) DO NOTHING RETURNING *",
                    (cand, body.title, body.description, actor.name),
                )
                row = await cur.fetchone()
                if row is not None:
                    break
            if row is None:
                if body.id is not None:
                    raise AppError(409, "list_id_taken", f"List id '{candidates[0]}' is already in use",
                                   hint="Pick another id, or omit id to get a generated one.")
                raise AppError(503, "id_space_exhausted", "Could not allocate a free list id", hint="Retry.")
            tx = ListTx(cur, row, actor, self.max_tasks, creating=True)
            await tx.log("list.create", None, {"title": body.title})
            if body.tasks:
                await tx.add(body.tasks, Placement())
            await notify(cur, row["id"], row["version"], "created")
            return await self._read(cur, row["id"])

    async def update_list(self, list_id: str, patch: ListPatch, actor: Actor, expected_version: int | None):
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            row = await self._lock(cur, list_id, expected_version)
            tx = ListTx(cur, row, actor, self.max_tasks)
            changes = {
                f: [row[f], getattr(patch, f)]
                for f in ("title", "description")
                if getattr(patch, f) is not None and getattr(patch, f) != row[f]
            }
            if changes:
                await cur.execute(
                    "UPDATE lists SET title = %s, description = %s WHERE id = %s",
                    (changes.get("title", [0, row["title"]])[1],
                     changes.get("description", [0, row["description"]])[1], list_id),
                )
                await tx.log("list.update", None, changes)
            await tx.finish()
            return await self._read(cur, list_id)

    async def archive_list(self, list_id: str, actor: Actor, expected_version: int | None, hard: bool = False):
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            row = await self._lock(cur, list_id, expected_version, allow_archived=True)
            if hard:
                await cur.execute("DELETE FROM lists WHERE id = %s", (list_id,))
                await notify(cur, list_id, row["version"], "deleted")
                return None
            if row["archived_at"] is None:
                tx = ListTx(cur, row, actor, self.max_tasks)
                await cur.execute("UPDATE lists SET archived_at = now() WHERE id = %s", (list_id,))
                await tx.log("list.archive")
                await tx.finish()
            return await self._read(cur, list_id)

    async def restore_list(self, list_id: str, actor: Actor) -> dict[str, Any]:
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            row = await self._lock(cur, list_id, None, allow_archived=True)
            if row["archived_at"] is not None:
                tx = ListTx(cur, row, actor, self.max_tasks)
                await cur.execute("UPDATE lists SET archived_at = NULL WHERE id = %s", (list_id,))
                await tx.log("list.restore")
                await tx.finish()
            return await self._read(cur, list_id)

    # -- task writes

    async def add_tasks(
        self, list_id: str, tasks: list[TaskIn], where: Placement, actor: Actor, expected_version: int | None
    ) -> dict[str, Any]:
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            tx = ListTx(cur, await self._lock(cur, list_id, expected_version), actor, self.max_tasks)
            nums = await tx.add(tasks, where)
            version = await tx.finish()
            await cur.execute(
                "SELECT * FROM tasks WHERE list_id = %s AND num = ANY(%s) ORDER BY position", (list_id, nums)
            )
            return {"list_id": list_id, "list_version": version, "tasks": [task_out(r) for r in await cur.fetchall()]}

    async def update_task(
        self, list_id: str, num: int, patch: TaskPatch, actor: Actor, expected_version: int | None
    ) -> dict[str, Any]:
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            tx = ListTx(cur, await self._lock(cur, list_id, expected_version), actor, self.max_tasks)
            row = await tx.update(num, patch)
            version = await tx.finish()
            return {**task_out(row), "list_id": list_id, "list_version": version}

    async def delete_task(self, list_id: str, num: int, actor: Actor, expected_version: int | None) -> dict:
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            tx = ListTx(cur, await self._lock(cur, list_id, expected_version), actor, self.max_tasks)
            await tx.delete(num)
            return {"list_id": list_id, "deleted": num, "list_version": await tx.finish()}

    async def move_task(
        self, list_id: str, num: int, where: Placement, actor: Actor, expected_version: int | None
    ) -> dict[str, Any]:
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            tx = ListTx(cur, await self._lock(cur, list_id, expected_version), actor, self.max_tasks)
            await tx.move(num, where)
            await tx.finish()
            return await self._read(cur, list_id)

    async def batch(self, list_id: str, body: BatchIn, actor: Actor, expected_version: int | None) -> dict:
        expected = body.expected_list_version if body.expected_list_version is not None else expected_version
        async with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            tx = ListTx(cur, await self._lock(cur, list_id, expected), actor, self.max_tasks)
            results: list[dict[str, Any]] = []
            for i, op in enumerate(body.ops):
                try:
                    if isinstance(op, OpAdd):
                        task = TaskIn(**{f: getattr(op, f) for f in TASK_FIELDS})
                        where = Placement(position=op.position, before=op.before, after=op.after)
                        results.append({"op": "add", "num": (await tx.add([task], where))[0]})
                    elif isinstance(op, OpUpdate):
                        row = await tx.update(op.num, op)
                        results.append({"op": "update", "num": op.num, "version": row["version"]})
                    elif isinstance(op, OpDelete):
                        await tx.delete(op.num)
                        results.append({"op": "delete", "num": op.num})
                    elif isinstance(op, OpMove):
                        await tx.move(op.num, op)
                        results.append({"op": "move", "num": op.num})
                except AppError as exc:
                    exc.extra["failed_op_index"] = i
                    exc.message = f"op {i} ({op.op}) failed, nothing was applied: {exc.message}"
                    raise
            version = await tx.finish()
            return {"list_id": list_id, "list_version": version, "results": results}
