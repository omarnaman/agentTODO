"""Idempotent, lock-protected SQL migration runner.

Migrations are ``migrations/NNNN_name.sql`` files applied in order, each in its own
transaction. A Postgres advisory lock makes concurrent runners (several replicas
starting at once) safe. Running it again is a no-op.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from importlib import resources

import psycopg
from psycopg import sql

log = logging.getLogger("agent_todo.migrate")

ADVISORY_LOCK_KEY = 727274
_FILE_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


def available_migrations() -> list[Migration]:
    out = []
    for entry in resources.files("agent_todo.migrations").iterdir():
        m = _FILE_RE.match(entry.name)
        if m:
            out.append(Migration(int(m.group(1)), m.group(2), entry.read_text()))
    return sorted(out, key=lambda m: m.version)


LATEST_VERSION = max((m.version for m in available_migrations()), default=0)

_BOOKKEEPING = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    integer PRIMARY KEY,
    name       text NOT NULL,
    checksum   text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


def _applied(conn: psycopg.Connection) -> dict[int, str]:
    exists = conn.execute("SELECT to_regclass('schema_migrations') IS NOT NULL").fetchone()[0]
    if not exists:
        return {}
    return dict(conn.execute("SELECT version, checksum FROM schema_migrations").fetchall())


def status(database_url: str) -> list[tuple[Migration, bool]]:
    with psycopg.connect(database_url) as conn:
        applied = _applied(conn)
    return [(m, m.version in applied) for m in available_migrations()]


def pending_count(conn: psycopg.Connection) -> int:
    applied = _applied(conn)
    return sum(1 for m in available_migrations() if m.version not in applied)


def migrate(database_url: str, *, strict: bool = False) -> list[Migration]:
    """Apply pending migrations; return the ones applied."""
    done: list[Migration] = []
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (ADVISORY_LOCK_KEY,))
        try:
            conn.execute(_BOOKKEEPING)
            applied = _applied(conn)
            for mig in available_migrations():
                if mig.version in applied:
                    if applied[mig.version] != mig.checksum:
                        msg = f"migration {mig.version:04d}_{mig.name} changed after it was applied"
                        if strict:
                            raise RuntimeError(msg)
                        log.warning(msg)
                    continue
                log.info("applying migration %04d_%s", mig.version, mig.name)
                with conn.transaction():
                    conn.execute(mig.sql.encode())
                    conn.execute(
                        "INSERT INTO schema_migrations (version, name, checksum) VALUES (%s, %s, %s)",
                        (mig.version, mig.name, mig.checksum),
                    )
                done.append(mig)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
    return done


def ensure_database(database_url: str) -> bool:
    """Create the target database if it is missing. Returns True if it was created.

    Connects to the ``postgres`` maintenance database on the same server. If that is
    not permitted, logs and returns False (the database may still exist).
    """
    info = psycopg.conninfo.conninfo_to_dict(database_url)
    dbname = info.get("dbname")
    if not dbname:
        return False
    try:
        with psycopg.connect(database_url):
            return False
    except psycopg.OperationalError as exc:
        if "does not exist" not in str(exc):
            raise
    maint = psycopg.conninfo.make_conninfo(database_url, dbname="postgres")
    try:
        with psycopg.connect(maint, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
        log.info("created database %s", dbname)
        return True
    except psycopg.Error as exc:
        log.warning("could not create database %s: %s", dbname, exc)
        return False
