"""Alembic environment for Borelia.

The database URL comes from backend.database so the app and the migrations can
never disagree about which file they are operating on (BORELIA_DB_PATH, or the
app default).

`render_as_batch=True` is required for SQLite: without it, autogenerate cannot
emit ALTER COLUMN / drop-constraint operations, because SQLite has no ALTER
COLUMN and the workaround is table rebuild.
"""

from __future__ import annotations

import pathlib
import sys

from alembic import context
from sqlalchemy import engine_from_config, event, pool

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.database import Base, SQLALCHEMY_DATABASE_URL, normalize_database_url  # noqa: E402
from backend import models  # noqa: E402,F401  (import registers the tables)

config = context.config
_ACTIVE_URL = (
    normalize_database_url(config.get_main_option("sqlalchemy.url"))
    if config.attributes.get("explicit_url") and config.get_main_option("sqlalchemy.url")
    else SQLALCHEMY_DATABASE_URL
)
config.set_main_option("sqlalchemy.url", _ACTIVE_URL)
_IS_SQLITE = _ACTIVE_URL.startswith("sqlite")

target_metadata = Base.metadata


def _include_object(obj, name, type_, reflected, compare_to):
    """Keep Alembic out of tables it does not own.

    `alembic_version` is Alembic's own bookkeeping, and SQLite's internal
    `sqlite_*` tables are not part of the application schema.
    """
    if type_ == "table" and name in {"alembic_version"}:
        return False
    if type_ == "table" and name.startswith("sqlite_"):
        return False
    return True


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of running it (alembic upgrade --sql)."""
    context.configure(
        url=_ACTIVE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=_IS_SQLITE,
        include_object=_include_object,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _set_sqlite_fk_pragma(dbapi_conn, enabled: bool) -> None:
    cur = dbapi_conn.cursor()
    try:
        cur.execute(f"PRAGMA foreign_keys={'ON' if enabled else 'OFF'}")
    finally:
        cur.close()


def run_migrations_online() -> None:
    supplied = config.attributes.get("connection")
    if supplied is not None:
        is_sqlite = supplied.dialect.name == "sqlite"
        toggled_pragma = False
        if is_sqlite and not supplied.in_transaction():
            raw = getattr(supplied, "connection", None)
            driver_conn = getattr(raw, "driver_connection", None) or raw
            if driver_conn is not None and hasattr(driver_conn, "cursor"):
                _set_sqlite_fk_pragma(driver_conn, False)
                toggled_pragma = True
        try:
            context.configure(
                connection=supplied,
                target_metadata=target_metadata,
                render_as_batch=is_sqlite,
                include_object=_include_object,
                compare_type=True,
                compare_server_default=True,
            )
            with context.begin_transaction():
                context.run_migrations()
        finally:
            if toggled_pragma and not supplied.in_transaction():
                raw = getattr(supplied, "connection", None)
                driver_conn = getattr(raw, "driver_connection", None) or raw
                if driver_conn is not None and hasattr(driver_conn, "cursor"):
                    _set_sqlite_fk_pragma(driver_conn, True)
        return

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    if connectable.dialect.name == "sqlite":
        @event.listens_for(connectable, "connect")
        def _disable_sqlite_fks(dbapi_conn, _rec):
            _set_sqlite_fk_pragma(dbapi_conn, False)

    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                render_as_batch=connection.dialect.name == "sqlite",
                include_object=_include_object,
                compare_type=True,
                compare_server_default=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
