"""Live events over Server-Sent Events, against a real server in a thread."""

from __future__ import annotations

import json
import queue
import socket
import threading
import time

import httpx2
import pytest
import uvicorn

from agent_todo.config import Settings
from agent_todo.main import create_app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live(clean):
    port = _free_port()
    app = create_app(Settings(database_url=clean, auto_migrate=False))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           timeout_graceful_shutdown=1))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            if httpx2.get(base + "/healthz").status_code == 200:
                break
        except httpx2.HTTPError:
            time.sleep(0.05)
    with httpx2.Client(base_url=base, headers={"X-Actor": "tester"}, timeout=10) as client:
        yield client
    server.should_exit = True
    thread.join(5)


class Listener:
    """Reads an SSE stream on a thread and hands parsed events to the test."""

    def __init__(self, client: httpx2.Client, path: str, headers: dict | None = None):
        self.events: queue.Queue = queue.Queue()
        self.comments: list[str] = []
        self.ended = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(client, path, headers or {}), daemon=True)
        self._thread.start()

    def _run(self, client, path, headers):
        try:
            with client.stream("GET", path, headers={"Accept": "text/event-stream", **headers},
                               timeout=httpx2.Timeout(10, read=30)) as resp:
                self.status = resp.status_code
                ev: dict = {}
                for line in resp.iter_lines():
                    if line.startswith(":"):
                        self.comments.append(line[1:].strip())
                    elif line.startswith("event:"):
                        ev["event"] = line[6:].strip()
                    elif line.startswith("id:"):
                        ev["id"] = line[3:].strip()
                    elif line.startswith("data:"):
                        ev["data"] = json.loads(line[5:].strip())
                    elif line == "" and ev:
                        self.events.put(ev)
                        ev = {}
        finally:
            self.ended.set()

    def next(self, timeout: float = 5) -> dict:
        return self.events.get(timeout=timeout)

    def none_within(self, seconds: float) -> bool:
        try:
            self.events.get(timeout=seconds)
            return False
        except queue.Empty:
            return True


def make_list(client, tasks=("a", "b", "c")) -> dict:
    r = client.post("/api/lists", json={"title": "Live", "tasks": [{"task": t} for t in tasks]})
    assert r.status_code == 201
    return r.json()


def test_snapshot_then_changes(live):
    data = make_list(live)
    lid = data["id"]
    sub = Listener(live, f"/api/lists/{lid}/events")
    first = sub.next()
    assert first["event"] == "snapshot" and first["id"] == "1"
    assert [t["task"] for t in first["data"]["list"]["tasks"]] == ["a", "b", "c"]

    live.patch(f"/api/lists/{lid}/tasks/2", json={"status": "done", "notes_append": "ok"})
    ev = sub.next()
    assert ev["event"] == "change" and ev["id"] == "2"
    d = ev["data"]
    assert d["from_version"] == 1 and d["version"] == 2
    assert [t["num"] for t in d["tasks"]] == [2] and d["tasks"][0]["status"] == "done"
    assert d["tasks"][0]["notes"].endswith("tester] ok")
    assert d["order"] == [1, 2, 3] and d["deleted"] == []
    assert d["list"]["counts"]["done"] == 1
    assert d["activity"][0]["actor"] == "tester"


def test_add_delete_move_are_deltas(live):
    lid = make_list(live)["id"]
    sub = Listener(live, f"/api/lists/{lid}/events")
    sub.next()  # snapshot
    live.post(f"/api/lists/{lid}/tasks", json={"tasks": [{"task": "d"}], "position": 0})
    ev = sub.next()["data"]
    assert ev["tasks"][0]["num"] == 4 and ev["order"] == [4, 1, 2, 3]
    live.delete(f"/api/lists/{lid}/tasks/2")
    ev = sub.next()["data"]
    assert ev["deleted"] == [2] and ev["order"] == [4, 1, 3] and ev["tasks"] == []
    live.post(f"/api/lists/{lid}/tasks/3/move", json={"position": 0})
    ev = sub.next()["data"]
    assert ev["order"] == [3, 4, 1] and ev["list"]["counts"]["total"] == 3


def test_batch_is_one_event(live):
    lid = make_list(live)["id"]
    sub = Listener(live, f"/api/lists/{lid}/events")
    sub.next()
    live.post(f"/api/lists/{lid}/batch", json={"ops": [
        {"op": "update", "num": 1, "status": "done"}, {"op": "update", "num": 2, "status": "blocked"},
        {"op": "add", "task": "e"}]})
    ev = sub.next()["data"]
    assert ev["version"] == 2 and {t["num"] for t in ev["tasks"]} == {1, 2, 4}
    assert sub.none_within(0.5)


def test_resume_with_last_event_id(live):
    lid = make_list(live)["id"]
    live.patch(f"/api/lists/{lid}/tasks/1", json={"status": "done"})       # v2
    live.patch(f"/api/lists/{lid}/tasks/3", json={"owner": "amy"})         # v3
    # up to date: no snapshot, only the "up to date" comment
    current = Listener(live, f"/api/lists/{lid}/events", {"Last-Event-ID": "3"})
    assert current.none_within(0.5)
    assert any("up to date" in c for c in current.comments)
    # behind: one catch-up delta from v1, no snapshot
    behind = Listener(live, f"/api/lists/{lid}/events?since=1")
    ev = behind.next()
    assert ev["event"] == "change" and ev["data"]["from_version"] == 1 and ev["data"]["version"] == 3
    assert {t["num"] for t in ev["data"]["tasks"]} == {1, 3}


def test_several_subscribers_get_the_same_events(live):
    lid = make_list(live)["id"]
    subs = [Listener(live, f"/api/lists/{lid}/events") for _ in range(3)]
    for s in subs:
        s.next()
    live.patch(f"/api/lists/{lid}/tasks/1", json={"task": "renamed"})
    for s in subs:
        assert s.next()["data"]["tasks"][0]["task"] == "renamed"


def test_list_deleted_ends_stream(live):
    lid = make_list(live)["id"]
    sub = Listener(live, f"/api/lists/{lid}/events")
    sub.next()
    live.delete(f"/api/lists/{lid}", params={"hard": "true"})
    assert sub.next()["event"] == "list_deleted"
    assert sub.ended.wait(3)


def test_archive_is_a_change(live):
    lid = make_list(live)["id"]
    sub = Listener(live, f"/api/lists/{lid}/events")
    sub.next()
    live.delete(f"/api/lists/{lid}")
    assert sub.next()["data"]["list"]["archived"] is True


def test_max_seconds_ends_cleanly(live):
    lid = make_list(live)["id"]
    sub = Listener(live, f"/api/lists/{lid}/events?max_seconds=1")
    sub.next()
    assert sub.ended.wait(4)
    assert any("max_seconds" in c for c in sub.comments)


def test_unknown_list_is_404(live):
    assert live.get("/api/lists/no-such-list/events").status_code == 404


def test_all_lists_stream(live):
    sub = Listener(live, "/api/events")
    time.sleep(0.3)
    lid = make_list(live)["id"]
    ev = sub.next()
    assert ev["event"] == "list" and ev["data"]["list"]["id"] == lid
    live.patch(f"/api/lists/{lid}/tasks/1", json={"status": "done"})
    ev = sub.next()
    assert ev["data"]["list"]["counts"]["done"] == 1


def test_cors_for_obsidian(live):
    r = live.options("/api/lists", headers={"Origin": "app://obsidian.md", "Access-Control-Request-Method": "POST",
                                            "Access-Control-Request-Headers": "content-type,x-actor"})
    assert r.headers.get("access-control-allow-origin") == "app://obsidian.md"
    r = live.post("/api/lists", json={"title": "from obsidian"}, headers={"Origin": "app://obsidian.md"})
    assert r.status_code == 201
