"""REST API under /api."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from . import events, render, wordids
from .errors import AppError, not_found_list
from .models import (
    BatchIn,
    ListCreate,
    ListPatch,
    MoveIn,
    Placement,
    TaskPatch,
    TasksAdd,
)
from .service import Actor, TodoService

router = APIRouter(prefix="/api")


# ---------------------------------------------------------------- helpers


def svc(request: Request) -> TodoService:
    return request.app.state.svc


def base_url(request: Request) -> str:
    configured = request.app.state.settings.public_base_url
    return (configured or str(request.base_url)).rstrip("/")


def list_urls(request: Request, list_id: str) -> dict[str, str]:
    base = base_url(request)
    return {
        "html": f"{base}/{list_id}",
        "md": f"{base}/{list_id}.md",
        "api": f"{base}/api/lists/{list_id}",
    }


def with_urls(request: Request, data: dict[str, Any]) -> dict[str, Any]:
    return {**data, "urls": list_urls(request, data["id"])}


def norm_id(raw: str) -> str:
    list_id = wordids.normalize(raw)
    if not wordids.is_well_formed(list_id):
        raise not_found_list(raw)
    return list_id


def actor_of(request: Request, body_actor: str | None = None) -> Actor:
    name = request.headers.get("x-actor") or body_actor or request.query_params.get("actor")
    return Actor.make(name, request.client.host if request.client else None)


def etag(version: int) -> str:
    return f'"v{version}"'


def parse_if_match(value: str | None) -> int | None:
    if not value or value.strip() == "*":
        return None
    tag = value.split(",")[0].strip().removeprefix("W/").strip('"').lstrip("v")
    try:
        return int(tag)
    except ValueError:
        raise AppError(400, "bad_if_match", f"Cannot read If-Match '{value}'",
                       hint='Send the ETag you got from GET, e.g. If-Match: "v14".') from None


async def guarded(coro, if_match: int | None):
    """Turn a version conflict caused by If-Match into 412 Precondition Failed."""
    try:
        return await coro
    except AppError as exc:
        if exc.code == "version_conflict" and if_match is not None:
            exc.status = 412
        raise


def _json(data: Any, status: int = 200, version: int | None = None, **headers: str) -> JSONResponse:
    if version is not None:
        headers["ETag"] = etag(version)
    return JSONResponse(data, status_code=status, headers=headers)


IfMatch = Annotated[str | None, Header(description='List version guard, e.g. "v14"')]


# ---------------------------------------------------------------- lists


@router.post("/lists", status_code=201, operation_id="create_list", summary="Create a list")
async def create_list(request: Request, body: ListCreate):
    data = with_urls(request, await svc(request).create_list(body, actor_of(request, body.actor)))
    return _json(data, 201, data["version"], Location=data["urls"]["api"])


@router.get("/lists", operation_id="find_lists", summary="List or search lists, most recently updated first")
async def find_lists(
    request: Request,
    q: str = "",
    include_archived: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
):
    if not request.app.state.settings.enable_list_index:
        raise AppError(403, "index_disabled", "Listing lists is turned off on this server",
                       hint="Ask whoever runs the server for the list id.")
    items = await svc(request).list_lists(q, include_archived, limit)
    return [{**i, "urls": list_urls(request, i["id"])} for i in items]


@router.post(
    "/lists/import", status_code=201, operation_id="import_csv",
    summary="Create a list from CSV (header: Task,Status,Owner,Area,Notes)",
    openapi_extra={"requestBody": {"required": True, "content": {"text/csv": {"schema": {"type": "string"}}}}},
)
async def import_csv(
    request: Request,
    title: Annotated[str, Query(min_length=1, max_length=500)],
    id: str | None = None,
):
    ctype = request.headers.get("content-type", "")
    if not ctype.startswith(("text/csv", "application/csv")):
        raise AppError(415, "unsupported_media_type", "Send the CSV with Content-Type: text/csv")
    try:
        tasks = render.parse_csv((await request.body()).decode("utf-8"))
    except UnicodeDecodeError:
        raise AppError(422, "bad_csv", "CSV must be UTF-8") from None
    except ValueError as exc:
        raise AppError(422, "bad_csv", str(exc), hint="First row must be a header with at least a Task column.")
    body = ListCreate(title=title, id=id, tasks=tasks)
    data = with_urls(request, await svc(request).create_list(body, actor_of(request)))
    return _json(data, 201, data["version"], Location=data["urls"]["api"])


@router.get("/lists/{list_id}", operation_id="get_list",
            summary="Get a list with its tasks (format=json|md|csv; filters status, owner, area)")
async def get_list(
    request: Request,
    list_id: str,
    format: Annotated[str, Query(pattern="^(json|md|markdown|csv)$")] = "json",
    status: str = "",
    owner: str = "",
    area: str = "",
    compact: bool = False,
    group: Annotated[str, Query(pattern="^(|area|status)$")] = "",
    if_none_match: Annotated[str | None, Header()] = None,
):
    list_id = norm_id(list_id)
    return await render_list(request, list_id, format, status, owner, area, compact, group, if_none_match)


async def render_list(request, list_id, fmt, status="", owner="", area="", compact=False, group="",
                      if_none_match=None) -> Response:
    service = svc(request)
    if if_none_match:
        version = await service.get_version(list_id)
        if version is not None and if_none_match.strip() in (etag(version), f"W/{etag(version)}"):
            return Response(status_code=304, headers={"ETag": etag(version)})
    data = with_urls(request, await service.get_list(list_id))
    tasks = render.filter_tasks(data["tasks"], status, owner, area)
    headers = {"ETag": etag(data["version"])}
    if fmt in ("md", "markdown"):
        text = render.to_markdown(data, tasks=tasks, compact=compact, group=group, urls=data["urls"])
        return PlainTextResponse(text, media_type="text/markdown; charset=utf-8", headers=headers)
    if fmt == "csv":
        return PlainTextResponse(render.to_csv(tasks), media_type="text/csv; charset=utf-8", headers=headers)
    if tasks is not data["tasks"]:
        data["tasks"] = tasks
    return JSONResponse(data, headers=headers)


@router.patch("/lists/{list_id}", operation_id="update_list", summary="Change a list's title or description")
async def update_list(request: Request, list_id: str, body: ListPatch, if_match: IfMatch = None):
    expected = parse_if_match(if_match)
    data = await guarded(
        svc(request).update_list(norm_id(list_id), body, actor_of(request, body.actor), expected), expected
    )
    return _json(with_urls(request, data), version=data["version"])


@router.delete("/lists/{list_id}", operation_id="archive_list",
               summary="Archive a list (hard=true deletes it permanently)")
async def archive_list(request: Request, list_id: str, hard: bool = False, if_match: IfMatch = None):
    expected = parse_if_match(if_match)
    data = await guarded(
        svc(request).archive_list(norm_id(list_id), actor_of(request), expected, hard), expected
    )
    if data is None:
        return Response(status_code=204)
    return _json(with_urls(request, data), version=data["version"])


@router.post("/lists/{list_id}/restore", operation_id="restore_list", summary="Un-archive a list")
async def restore_list(request: Request, list_id: str):
    data = await svc(request).restore_list(norm_id(list_id), actor_of(request))
    return _json(with_urls(request, data), version=data["version"])


@router.get("/lists/{list_id}/activity", operation_id="get_activity",
            summary="Recent changes, newest first; since_id returns only newer events")
async def get_activity(
    request: Request,
    list_id: str,
    since_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
):
    return await svc(request).get_activity(norm_id(list_id), since_id, limit)


# ---------------------------------------------------------------- tasks


@router.post("/lists/{list_id}/tasks", status_code=201, operation_id="add_tasks",
             summary="Add tasks (appended unless position/before/after is given)")
async def add_tasks(request: Request, list_id: str, body: TasksAdd, if_match: IfMatch = None):
    expected = parse_if_match(if_match)
    where = Placement(position=body.position, before=body.before, after=body.after)
    data = await guarded(
        svc(request).add_tasks(norm_id(list_id), body.tasks, where, actor_of(request, body.actor), expected),
        expected,
    )
    return _json(data, 201, data["list_version"])


@router.get("/lists/{list_id}/tasks/{num}", operation_id="get_task", summary="Get one task")
async def get_task(request: Request, list_id: str, num: int):
    return await svc(request).get_task(norm_id(list_id), num)


@router.patch("/lists/{list_id}/tasks/{num}", operation_id="update_task",
              summary="Change a task: send only the fields to change")
async def update_task(request: Request, list_id: str, num: int, body: TaskPatch, if_match: IfMatch = None):
    expected = parse_if_match(if_match)
    data = await guarded(
        svc(request).update_task(norm_id(list_id), num, body, actor_of(request, body.actor), expected), expected
    )
    return _json(data, version=data["list_version"])


@router.delete("/lists/{list_id}/tasks/{num}", operation_id="delete_task", summary="Delete a task")
async def delete_task(request: Request, list_id: str, num: int, if_match: IfMatch = None):
    expected = parse_if_match(if_match)
    data = await guarded(svc(request).delete_task(norm_id(list_id), num, actor_of(request), expected), expected)
    return _json(data, version=data["list_version"])


@router.post("/lists/{list_id}/tasks/{num}/move", operation_id="move_task",
             summary="Move a task (give position, before or after)")
async def move_task(request: Request, list_id: str, num: int, body: MoveIn, if_match: IfMatch = None):
    expected = parse_if_match(if_match)
    where = Placement(position=body.position, before=body.before, after=body.after)
    data = await guarded(
        svc(request).move_task(norm_id(list_id), num, where, actor_of(request, body.actor), expected), expected
    )
    return _json(with_urls(request, data), version=data["version"])


@router.post("/lists/{list_id}/batch", operation_id="batch",
             summary="Apply several add/update/delete/move ops atomically")
async def batch(request: Request, list_id: str, body: BatchIn, if_match: IfMatch = None):
    expected = parse_if_match(if_match)
    data = await guarded(
        svc(request).batch(norm_id(list_id), body, actor_of(request, body.actor), expected), expected
    )
    return _json(data, version=data["list_version"])


# ---------------------------------------------------------------- live events

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}


def _since(last_event_id: str | None, since: int | None) -> int | None:
    if since is not None:
        return since
    if last_event_id and last_event_id.strip().isdigit():
        return int(last_event_id.strip())
    return None


@router.get(
    "/lists/{list_id}/events", operation_id="list_events",
    summary="Subscribe to a list's changes (Server-Sent Events)",
    description=(
        "A text/event-stream. The first event is `snapshot` (the whole list), or, when `since` or the "
        "Last-Event-ID header gives a version, a `change` with only what happened after it. Then one "
        "`change` event per committed change, carrying the changed tasks in full, `deleted` task numbers, "
        "the complete task `order`, the list's metadata and counts, and the activity entries; apply it "
        "without refetching. Each event's id is the list version. `list_deleted` ends the stream. "
        "Comment lines are heartbeats. `max_seconds` ends the stream cleanly so a client with a request "
        "timeout can reconnect with Last-Event-ID."
    ),
    response_class=StreamingResponse,
)
async def list_events(
    request: Request,
    list_id: str,
    since: Annotated[int | None, Query(ge=0, description="version the client already has")] = None,
    max_seconds: Annotated[float | None, Query(ge=1, le=86400)] = None,
    last_event_id: Annotated[str | None, Header()] = None,
):
    list_id = norm_id(list_id)
    if await svc(request).get_version(list_id) is None:
        raise not_found_list(list_id)
    stream = events.list_stream(request.app.state.hub, list_id, _since(last_event_id, since), max_seconds)
    return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)


@router.get(
    "/events", operation_id="all_events",
    summary="Subscribe to changes of every list (Server-Sent Events, summaries only)",
    description="`list` events carry the list's summary (title, version, counts); `list_deleted` its id.",
    response_class=StreamingResponse,
)
async def all_events(request: Request, max_seconds: Annotated[float | None, Query(ge=1, le=86400)] = None):
    if not request.app.state.settings.enable_list_index:
        raise AppError(403, "index_disabled", "Listing lists is turned off on this server",
                       hint="Subscribe to one list at /api/lists/<id>/events instead.")
    stream = events.all_lists_stream(request.app.state.hub, max_seconds)
    return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)
