"""Command line: ``agent-todo serve | init-db | migrate | check | new-id``."""

from __future__ import annotations

import argparse
import logging
import sys

import psycopg

from . import __version__, migrate, wordids
from .config import get_settings


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    settings = get_settings()
    settings.require_db()
    uvicorn.run(
        "agent_todo.main:create_app",
        factory=True,
        host=args.host or settings.host,
        port=args.port or settings.port,
        log_level=settings.log_level,
        proxy_headers=True,
        forwarded_allow_ips="*",
        timeout_graceful_shutdown=5,  # event streams never end on their own
    )
    return 0


def _init_db(args: argparse.Namespace) -> int:
    url = get_settings().require_db()
    created = migrate.ensure_database(url)
    applied = migrate.migrate(url)
    print(f"database: {'created' if created else 'exists'}")
    print(f"migrations applied: {len(applied)} ({', '.join(f'{m.version:04d}_{m.name}' for m in applied) or 'none'})")
    if args.with_sample:
        list_id = _sample(url)
        print(f"sample list: {list_id}")
    print("ready")
    return 0


def _sample(url: str) -> str:
    from psycopg.types.json import Jsonb

    with psycopg.connect(url) as conn:
        for _ in range(10):
            list_id = wordids.generate()
            row = conn.execute(
                "INSERT INTO lists (id, title, description, created_by, next_task_num) VALUES (%s, %s, %s, 'init-db', 4)"
                " ON CONFLICT DO NOTHING RETURNING id",
                (list_id, "Sample: launch the todo service", "A demo list created by init-db --with-sample."),
            ).fetchone()
            if row:
                break
        tasks = [
            (1, 0, "Deploy the container", "done", "ops", "Setup"),
            (2, 1, "Point agents at /llms.txt", "in_progress", "ops", "Agents"),
            (3, 2, "Install the Claude Code plugin", "todo", "", "Agents"),
        ]
        for num, pos, task, status, owner, area in tasks:
            conn.execute(
                "INSERT INTO tasks (list_id, num, position, task, status, owner, area, updated_by)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, 'init-db')",
                (list_id, num, pos, task, status, owner, area),
            )
        conn.execute(
            "INSERT INTO activity (list_id, actor, action, changes, list_version) VALUES (%s, 'init-db', 'list.create', %s, 1)",
            (list_id, Jsonb({"title": "sample"})),
        )
    return list_id


def _migrate(args: argparse.Namespace) -> int:
    url = get_settings().require_db()
    if args.status:
        for mig, done in migrate.status(url):
            print(f"{'applied' if done else 'pending'}  {mig.version:04d}_{mig.name}")
        return 0
    applied = migrate.migrate(url, strict=args.strict)
    print(f"applied {len(applied)} migration(s)")
    return 0


def _check(_: argparse.Namespace) -> int:
    url = get_settings().require_db()
    try:
        with psycopg.connect(url, connect_timeout=5) as conn:
            pending = migrate.pending_count(conn)
    except psycopg.Error as exc:
        print(f"database unreachable: {exc}", file=sys.stderr)
        return 1
    if pending:
        print(f"{pending} migration(s) pending; run 'agent-todo migrate' or 'agent-todo init-db'", file=sys.stderr)
        return 1
    print("ok")
    return 0


def _new_id(_: argparse.Namespace) -> int:
    print(wordids.generate())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-todo", description="Agent Todo service")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("serve", help="run the HTTP service")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(fn=_serve)

    p = sub.add_parser("init-db", help="first-time setup: create the database if missing, then migrate")
    p.add_argument("--with-sample", action="store_true", help="also create a demo list")
    p.set_defaults(fn=_init_db)

    p = sub.add_parser("migrate", help="apply pending migrations")
    p.add_argument("--status", action="store_true", help="list migrations and whether they are applied")
    p.add_argument("--strict", action="store_true", help="fail if an applied migration file changed")
    p.set_defaults(fn=_migrate)

    sub.add_parser("check", help="exit 0 if the database is reachable and migrated").set_defaults(fn=_check)
    sub.add_parser("new-id", help="print a random three-word id").set_defaults(fn=_new_id)

    args = parser.parse_args(argv)
    logging.basicConfig(level=get_settings().log_level.upper(), format="%(levelname)s %(name)s: %(message)s")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
