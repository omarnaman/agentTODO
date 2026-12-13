"""Tests run against a real Postgres.

Set TEST_DATABASE_URL to use an existing server (it must be a throwaway database);
otherwise a postgres:17-alpine container is started with testcontainers.
"""

from __future__ import annotations

import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from agent_todo import migrate
from agent_todo.config import Settings
from agent_todo.main import create_app


@pytest.fixture(scope="session")
def database_url():
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        yield url
        return
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:17-alpine", driver=None) as pg:
        yield pg.get_connection_url()


@pytest.fixture(scope="session")
def migrated(database_url):
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS activity, tasks, lists, schema_migrations CASCADE")
    migrate.migrate(database_url)
    return database_url


@pytest.fixture
def clean(migrated):
    with psycopg.connect(migrated, autocommit=True) as conn:
        conn.execute("TRUNCATE lists CASCADE")
    return migrated


def make_client(database_url: str, **overrides) -> TestClient:
    settings = Settings(database_url=database_url, auto_migrate=False, **overrides)
    return TestClient(create_app(settings), headers={"X-Actor": "tester"})


@pytest.fixture
def client(clean):
    with make_client(clean) as c:
        yield c


@pytest.fixture
def new_list(client):
    def _make(title="Ship v1", tasks=None, **extra):
        body = {"title": title, **extra}
        if tasks is not None:
            body["tasks"] = [t if isinstance(t, dict) else {"task": t} for t in tasks]
        r = client.post("/api/lists", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    return _make
