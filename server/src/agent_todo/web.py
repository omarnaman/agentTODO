"""Operator web UI and content-negotiated short URLs (``/<id>``, ``/<id>.md``)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, PackageLoader, select_autoescape

from . import __version__, wordids
from .agent_help import render_guide
from .api import base_url, list_urls, render_list, svc
from .errors import AppError

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(
    env=Environment(loader=PackageLoader("agent_todo", "templates"), autoescape=select_autoescape(["html"]))
)
FORMATS = {"md": "md", "markdown": "md", "json": "json", "csv": "csv", "txt": "md"}


def wants_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "")


@router.get("/")
async def index(request: Request):
    if not wants_html(request):
        return PlainTextResponse(render_guide(base_url(request)))
    settings = request.app.state.settings
    lists = await svc(request).list_lists(limit=100) if settings.enable_list_index else None
    return templates.TemplateResponse(
        request, "index.html", {"lists": lists, "base": base_url(request), "version": __version__}
    )


@router.get("/{slug}")
async def short_url(request: Request, slug: str):
    stem, dot, ext = slug.rpartition(".")
    fmt = FORMATS.get(ext.lower()) if dot else None
    raw = stem if fmt else slug
    list_id = wordids.normalize(raw)
    if not wordids.is_well_formed(list_id):
        if wants_html(request):
            return HTMLResponse("<p>Not found. <a href='/'>Back</a></p>", status_code=404)
        raise AppError(404, "not_found", f"Nothing at /{slug}", hint="List URLs look like /amber-falcon-river.")
    if list_id != raw and fmt is None:
        return RedirectResponse(f"/{list_id}", status_code=307)
    q = request.query_params
    if fmt is None and wants_html(request):
        data = await svc(request).get_list(list_id)
        data["urls"] = list_urls(request, list_id)
        return templates.TemplateResponse(
            request, "list.html", {"data": data, "base": base_url(request), "version": __version__}
        )
    return await render_list(
        request, list_id, fmt or "md",
        status=q.get("status", ""), owner=q.get("owner", ""), area=q.get("area", ""),
        compact=q.get("compact", "") in ("1", "true", "yes"), group=q.get("group", ""),
        if_none_match=request.headers.get("if-none-match"),
    )
