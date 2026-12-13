"""Live list events: Postgres LISTEN/NOTIFY fanned out to Server-Sent Events subscribers.

Every committed change calls ``pg_notify`` (see ``service.notify``), so changes made by
any replica of the service reach the subscribers of every replica. Each process holds
one dedicated listening connection. For each notification it builds one change event
(one read, whatever the number of subscribers) and queues it to each subscriber of that
list. The event carries the changed rows, so subscribers never fetch.

A subscriber that falls behind (a full queue, or a lost listening connection) catches up
with one delta from the version it last delivered.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import psycopg

from .service import NOTIFY_CHANNEL, TodoService

log = logging.getLogger("agent_todo.events")

HEARTBEAT_SECONDS = 15
QUEUE_SIZE = 64
CLOSED = object()


@dataclass(eq=False)
class Subscriber:
    list_id: str | None  # None: every list (summaries)
    version: int | None = None  # last version delivered to the client
    lagging: bool = False
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(QUEUE_SIZE))

    def put(self, item: Any) -> None:
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            self.lagging = True


class EventHub:
    def __init__(self, database_url: str, svc: TodoService) -> None:
        self.database_url = database_url
        self.svc = svc
        self.by_list: dict[str, set[Subscriber]] = {}
        self.everything: set[Subscriber] = set()
        self.ready = asyncio.Event()
        self._task: asyncio.Task | None = None

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        self._task = asyncio.create_task(self._listen(), name="agent-todo-events")

    async def close(self) -> None:
        for sub in [*self.everything, *(s for subs in self.by_list.values() for s in subs)]:
            with contextlib.suppress(asyncio.QueueFull):
                sub.queue.put_nowait(CLOSED)
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _listen(self) -> None:
        delay = 1.0
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(self.database_url, autocommit=True) as conn:
                    await conn.execute(f"LISTEN {NOTIFY_CHANNEL}")
                    if self.ready.is_set():
                        self._mark_all_lagging()  # we may have missed notifications while down
                    self.ready.set()
                    delay = 1.0
                    async for note in conn.notifies():
                        try:
                            await self._dispatch(json.loads(note.payload))
                        except Exception:  # noqa: BLE001 - one bad event must not stop the hub
                            log.exception("failed to dispatch %s", note.payload)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("event listener lost its connection (%s); reconnecting in %.0fs", exc, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    def _mark_all_lagging(self) -> None:
        for subs in self.by_list.values():
            for sub in subs:
                sub.lagging = True
                sub.put(None)  # wake it up

    # ------------------------------------------------------------ subscriptions

    def subscribe(self, list_id: str | None) -> Subscriber:
        sub = Subscriber(list_id)
        if list_id is None:
            self.everything.add(sub)
        else:
            self.by_list.setdefault(list_id, set()).add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        if sub.list_id is None:
            self.everything.discard(sub)
            return
        subs = self.by_list.get(sub.list_id)
        if subs is not None:
            subs.discard(sub)
            if not subs:
                del self.by_list[sub.list_id]

    def subscriber_count(self) -> int:
        return len(self.everything) + sum(len(s) for s in self.by_list.values())

    async def _dispatch(self, note: dict[str, Any]) -> None:
        list_id = note["list_id"]
        subs = list(self.by_list.get(list_id, ()))
        if subs:
            if note.get("kind") == "deleted":
                event: dict[str, Any] | None = {"type": "list_deleted", "list_id": list_id}
            else:
                known = [s.version for s in subs if s.version is not None]
                base = min(known) if known else note["version"] - 1
                event = await self.svc.change_event(list_id, base)
            if event is not None:
                for sub in subs:
                    sub.put(event)
        if self.everything:
            if note.get("kind") == "deleted":
                summary: dict[str, Any] = {"type": "list_deleted", "list_id": list_id}
            else:
                item = await self.svc.list_summary(list_id)
                summary = {"type": "list", "list_id": list_id, "list": item} if item else {
                    "type": "list_deleted", "list_id": list_id}
            for sub in list(self.everything):
                sub.put(summary)


# ---------------------------------------------------------------- SSE framing


def sse(event: dict[str, Any] | None = None, *, comment: str | None = None, retry: int | None = None) -> str:
    if comment is not None:
        return f": {comment}\n\n"
    out = []
    if retry is not None:
        out.append(f"retry: {retry}")
    if event is not None:
        if "version" in event:
            out.append(f"id: {event['version']}")
        out.append(f"event: {event['type']}")
        out.append("data: " + json.dumps(event, separators=(",", ":"), default=str))
    return "\n".join(out) + "\n\n"


async def list_stream(
    hub: EventHub, list_id: str, since: int | None, max_seconds: float | None
) -> AsyncIterator[str]:
    """One subscriber's SSE stream for a list.

    Starts with a snapshot, or, when ``since`` (Last-Event-ID) is given, with only what
    changed after it (nothing if the client is current). Then one event per change.
    """
    svc = hub.svc
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max_seconds if max_seconds else None
    sub = hub.subscribe(list_id)  # before the first read, so no change can slip between
    try:
        yield sse(retry=3000)
        if since is None:
            first: dict[str, Any] | None = await svc.snapshot_event(list_id)
        else:
            first = await svc.change_event(list_id, since)
            if first is None:
                sub.version = since
                yield sse(comment=f"up to date at v{since}")
        if first is not None:
            yield sse(first)
            if first["type"] == "list_deleted":
                return
            sub.version = first["version"]

        while True:
            timeout = HEARTBEAT_SECONDS
            if deadline is not None:
                left = deadline - loop.time()
                if left <= 0:
                    yield sse(comment="max_seconds reached; reconnect with Last-Event-ID")
                    return
                timeout = min(timeout, left)
            try:
                item = await asyncio.wait_for(sub.queue.get(), timeout)
            except TimeoutError:
                yield sse(comment="ping")
                continue
            if item is CLOSED:
                return
            if sub.lagging:
                sub.lagging = False
                while not sub.queue.empty():
                    sub.queue.get_nowait()
                item = await svc.change_event(list_id, sub.version or 0)
            if item is None:
                continue
            if item["type"] == "list_deleted":
                yield sse(item)
                return
            if item["version"] <= (sub.version or 0):
                continue  # already delivered (coalesced notifications)
            if item["type"] == "change" and item["from_version"] > (sub.version or 0):
                item = await svc.change_event(list_id, sub.version or 0)  # fill the gap
                if item is None:
                    continue
            yield sse(item)
            sub.version = item["version"]
    finally:
        hub.unsubscribe(sub)


async def all_lists_stream(hub: EventHub, max_seconds: float | None) -> AsyncIterator[str]:
    """Summaries of every list that changes: for index pages and dashboards."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max_seconds if max_seconds else None
    sub = hub.subscribe(None)
    try:
        yield sse(retry=3000)
        while True:
            timeout = HEARTBEAT_SECONDS
            if deadline is not None:
                left = deadline - loop.time()
                if left <= 0:
                    return
                timeout = min(timeout, left)
            try:
                item = await asyncio.wait_for(sub.queue.get(), timeout)
            except TimeoutError:
                yield sse(comment="ping")
                continue
            if item is CLOSED:
                return
            if item is not None:
                yield sse(item)
    finally:
        hub.unsubscribe(sub)
