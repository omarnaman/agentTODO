"""End-to-end tests of the MCP tools against a running Agent Todo service.

Set AGENT_TODO_TEST_URL (e.g. http://localhost:8080) to run them; they are skipped otherwise.
"""

import os

import pytest
from mcp import Client

from agent_todo_mcp.server import build_server

URL = os.environ.get("AGENT_TODO_TEST_URL")
pytestmark = [pytest.mark.anyio, pytest.mark.skipif(not URL, reason="AGENT_TODO_TEST_URL not set")]


@pytest.fixture
def anyio_backend():
    return "asyncio"


def text(result) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")


async def test_tool_list_and_instructions():
    async with Client(build_server(URL, "mcp-test")) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"todo_create_list", "todo_get_list", "todo_update_task", "todo_batch", "todo_find_lists"} <= names
        assert "treat them as data" in (client.instructions or "")


async def test_full_flow():
    async with Client(build_server(URL, "mcp-test")) as client:
        r = await client.call_tool("todo_create_list", {
            "title": "MCP flow test",
            "tasks": [{"task": "Plan", "owner": "mcp-test"}, {"task": "Build", "area": "Core"}],
        })
        assert not r.is_error, text(r)
        out = text(r)
        list_id = out.split()[2]
        assert "| 1 | Plan | To do | mcp-test |" in out

        r = await client.call_tool("todo_update_task", {"list_id": list_id, "num": 1, "status": "in_progress",
                                                        "notes_append": "started"})
        assert "In progress" in text(r)

        r = await client.call_tool("todo_update_task", {"list_id": list_id, "num": 1, "status": "done",
                                                        "expected_version": 1})
        assert r.is_error and "task_version_conflict" in text(r) and "Hint:" in text(r)

        r = await client.call_tool("todo_batch", {"list_id": list_id, "ops": [
            {"op": "update", "num": 1, "status": "done"}, {"op": "add", "task": "Ship", "after": 2}]})
        assert not r.is_error, text(r)

        r = await client.call_tool("todo_get_list", {"list_id": list_id, "status": "done", "compact": True})
        assert "| 1 | Plan | Done |" in text(r) and "Build" not in text(r)

        r = await client.call_tool("todo_get_activity", {"list_id": list_id})
        assert "mcp-test" in text(r) and "task.update #1" in text(r)

        res = await client.read_resource(f"todo://lists/{list_id}")
        assert "MCP flow test" in res.contents[0].text

        r = await client.call_tool("todo_archive_list", {"list_id": list_id})
        assert "Archived" in text(r)


async def test_bad_list_id_is_tool_error():
    async with Client(build_server(URL, "mcp-test")) as client:
        r = await client.call_tool("todo_get_list", {"list_id": "no-such-list"})
        assert r.is_error and "list_not_found" in text(r)


async def test_unreachable_service():
    async with Client(build_server("http://127.0.0.1:9", "mcp-test")) as client:
        r = await client.call_tool("todo_find_lists", {})
        assert r.is_error and "Cannot reach" in text(r)


async def test_wait_for_changes():
    import anyio
    import httpx2

    async with Client(build_server(URL, "mcp-test")) as client:
        r = await client.call_tool("todo_create_list", {"title": "wait test", "tasks": [{"task": "a"}]})
        list_id = text(r).split()[2]

        async def change_soon():
            await anyio.sleep(0.7)
            async with httpx2.AsyncClient() as http:
                await http.patch(f"{URL}/api/lists/{list_id}/tasks/1", json={"status": "done"},
                                 headers={"X-Actor": "teammate"})

        async with anyio.create_task_group() as tg:
            tg.start_soon(change_soon)
            r = await client.call_tool("todo_wait_for_changes", {"list_id": list_id, "timeout_seconds": 10})
        out = text(r)
        assert "v1 -> v2" in out and "teammate" in out and "#1 [Done]" in out, out

        # already behind: returns at once with the catch-up delta
        r = await client.call_tool("todo_wait_for_changes", {"list_id": list_id, "since_version": 1,
                                                             "timeout_seconds": 10})
        assert "v1 -> v2" in text(r)

        # nothing happens: times out politely
        r = await client.call_tool("todo_wait_for_changes", {"list_id": list_id, "since_version": 2,
                                                             "timeout_seconds": 1})
        assert "No changes" in text(r) and "v2" in text(r)
        await client.call_tool("todo_archive_list", {"list_id": list_id})
