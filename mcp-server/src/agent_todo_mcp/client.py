"""Thin async client for the Agent Todo REST API."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx2


class TodoApiError(Exception):
    def __init__(self, status: int, code: str, message: str, hint: str | None = None, extra: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.hint = hint
        self.extra = extra or {}

    def __str__(self) -> str:
        text = f"{self.message} [{self.code}, HTTP {self.status}]"
        if self.hint:
            text += f"\nHint: {self.hint}"
        current = self.extra.get("current")
        if isinstance(current, dict) and "num" in current:
            text += (
                f"\nCurrent task #{current['num']} (version {current['version']}): "
                f"status={current['status']}, owner={current['owner']!r}, task={current['task']!r}"
            )
        return text


class TodoClient:
    def __init__(self, base_url: str, actor: str, transport: httpx2.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.actor = actor
        self._http = httpx2.AsyncClient(
            base_url=self.base_url,
            timeout=15.0,
            transport=transport,
            headers={"User-Agent": "agent-todo-mcp"},
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def request(
        self, method: str, path: str, *, json: Any = None, params: dict | None = None, actor: str | None = None,
        headers: dict | None = None, raw: bool = False,
    ) -> Any:
        hdrs = {"X-Actor": actor or self.actor, **(headers or {})}
        params = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        try:
            resp = await self._http.request(method, path, json=json, params=params, headers=hdrs)
        except httpx2.HTTPError as exc:
            raise TodoApiError(
                0, "unreachable", f"Cannot reach the Agent Todo service at {self.base_url}: {exc}",
                hint="Check that the service is running and AGENT_TODO_URL points at it.",
            ) from exc
        if resp.status_code >= 400:
            try:
                err = resp.json().get("error", {})
            except ValueError:
                err = {}
            raise TodoApiError(
                resp.status_code,
                err.get("code", "http_error"),
                err.get("message", resp.text[:300] or f"HTTP {resp.status_code}"),
                err.get("hint"),
                {k: v for k, v in err.items() if k not in ("code", "message", "hint")},
            )
        if resp.status_code == 204:
            return None
        return resp.text if raw else resp.json()

    async def events(self, list_id: str, since: int | None, max_seconds: float) -> AsyncIterator[dict[str, Any]]:
        """Yield parsed events from the list's Server-Sent Events stream until it ends."""
        params: dict[str, Any] = {"max_seconds": max(1, int(max_seconds))}
        if since is not None:
            params["since"] = since
        try:
            async with self._http.stream(
                "GET", f"/api/lists/{list_id}/events", params=params,
                headers={"Accept": "text/event-stream"},
                timeout=httpx2.Timeout(10.0, read=max_seconds + 30),
            ) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    try:
                        err = json.loads(body).get("error", {})
                    except ValueError:
                        err = {}
                    raise TodoApiError(resp.status_code, err.get("code", "http_error"),
                                       err.get("message", f"HTTP {resp.status_code}"), err.get("hint"))
                data: list[str] = []
                async for line in resp.aiter_lines():
                    if line.startswith("data:"):
                        data.append(line[5:].lstrip())
                    elif line == "" and data:
                        yield json.loads("\n".join(data))
                        data = []
        except httpx2.HTTPError as exc:
            raise TodoApiError(0, "unreachable", f"Event stream from {self.base_url} failed: {exc}",
                               hint="Check that the service is running and AGENT_TODO_URL points at it.") from exc
