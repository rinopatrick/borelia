"""Copy/verify/rollback Borelia data between databases.

The target must be empty. Copy initializes the target schema via Alembic
migrations, streams rows in FK order, verifies row counts and content hashes,
and deletes the copied rows if verification fails. On PostgreSQL, identity
sequences are advanced afterwards.

Usage:
  python -m backend.pg_tools copy --source sqlite:///backend/borelia.db \
      --target postgresql+psycopg://user:pass@host/borelia
  python -m backend.pg_tools verify --source ... --target ...
  python -m backend.pg_tools rollback --target ... --confirm
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import sys
from decimal import Decimal
from typing import Any

from alembic import command
from sqlalchemy import LargeBinary, create_engine, func, inspect, select, text
from sqlalchemy.engine import Engine

try:
    from database import normalize_database_url
    from models import Base
    from schema import _alembic_config
except ImportError:
    from backend.database import normalize_database_url
    from backend.models import Base
    from backend.schema import _alembic_config


def _engine(url: str) -> Engine:
    norm = normalize_database_url(url)
    if norm.startswith("sqlite"):
        return create_engine(norm)
    return create_engine(norm, pool_pre_ping=True)


def _value(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"__bytes__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, (dt.datetime, dt.date)):
        return {"__date__": value.isoformat()}
    if isinstance(value, Decimal):
        return {"__decimal__": str(value)}
    return value


def _raw_map(table, row) -> dict:
    return {c.name: row._mapping[c.name] for c in table.columns}


def _row_map(table, row) -> dict:
    return {c.name: _value(row._mapping[c.name]) for c in table.columns}


def _order_columns(table):
    pk = list(table.primary_key.columns)
    if pk:
        return pk
    non_blob = [c for c in table.columns if not isinstance(c.type, LargeBinary)]
    return non_blob or list(table.columns)


def _stream_table_digest(conn, table, batch_size: int = 1000) -> tuple[int, str]:
    h = hashlib.sha256()
    count = 0
    order_cols = _order_columns(table)
    stmt = select(table).order_by(*order_cols)
    res = conn.execution_options(stream_results=True).execute(stmt)
    try:
        step = max(1, int(batch_size or 1000))
        while True:
            rows = res.fetchmany(step)
            if not rows:
                break
            for row in rows:
                h.update(
                    json.dumps(
                        _row_map(table, row),
                        sort_keys=True,
                        separators=(",", ":"),
                        default=str,
                    ).encode("utf-8")
                )
                h.update(b"\n")
                count += 1
    finally:
        res.close()
    return count, h.hexdigest()


def _count(engine: Engine, table) -> int:
    with engine.connect() as conn:
        return int(conn.execute(select(func.count()).select_from(table)).scalar() or 0)


def _snapshot(engine: Engine, batch_size: int = 1000) -> dict[str, dict]:
    out = {}
    with engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            count, digest = _stream_table_digest(conn, table, batch_size=batch_size)
            out[table.name] = {"count": count, "hash": digest}
    return out


def verify_database(source_url: str, target_url: str, batch_size: int = 1000) -> dict:
    src, dst = _engine(source_url), _engine(target_url)
    try:
        with src.connect() as sc, dst.connect() as dc:
            report = {}
            for table in Base.metadata.sorted_tables:
                scount, sh = _stream_table_digest(sc, table, batch_size=batch_size)
                dcount, dh = _stream_table_digest(dc, table, batch_size=batch_size)
                report[table.name] = {
                    "source_count": scount,
                    "target_count": dcount,
                    "source_hash": sh,
                    "target_hash": dh,
                    "ok": scount == dcount and sh == dh,
                }
        return {"ok": all(v["ok"] for v in report.values()), "tables": report}
    finally:
        src.dispose()
        dst.dispose()


def _delete_all(engine: Engine) -> None:
    with engine.begin() as conn:
        existing = set(inspect(conn).get_table_names())
        sqlite_trigger_sql: str | None = None
        pg_has_trigger = False

        if "audit_log" in existing:
            if conn.dialect.name == "postgresql":
                pg_has_trigger = bool(
                    conn.execute(
                        text(
                            "SELECT 1 FROM pg_trigger t "
                            "JOIN pg_class c ON c.oid = t.tgrelid "
                            "WHERE c.relname = 'audit_log' "
                            "AND t.tgname = 'trg_audit_log_no_delete' "
                            "AND NOT t.tgisinternal"
                        )
                    ).first()
                )
                if pg_has_trigger:
                    conn.execute(text("ALTER TABLE audit_log DISABLE TRIGGER trg_audit_log_no_delete"))
            elif conn.dialect.name == "sqlite":
                sqlite_trigger_sql = conn.execute(
                    text(
                        "SELECT sql FROM sqlite_master "
                        "WHERE type='trigger' AND name='trg_audit_log_no_delete'"
                    )
                ).scalar()
                if sqlite_trigger_sql:
                    conn.execute(text("DROP TRIGGER IF EXISTS trg_audit_log_no_delete"))

        try:
            for table in reversed(Base.metadata.sorted_tables):
                if table.name in existing:
                    conn.execute(table.delete())
        finally:
            if pg_has_trigger:
                conn.execute(text("ALTER TABLE audit_log ENABLE TRIGGER trg_audit_log_no_delete"))
            elif sqlite_trigger_sql:
                conn.execute(text(sqlite_trigger_sql))


def _advance_sequences(engine: Engine) -> None:
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if "id" not in table.c:
                continue
            seq = conn.execute(text("SELECT pg_get_serial_sequence(:t, 'id')"), {"t": table.name}).scalar()
            if seq:
                safe = table.name.replace('"', '""')
                # Table name comes solely from SQLAlchemy Base.metadata.sorted_tables.
                stmt = (
                    f'SELECT setval(:seq, COALESCE((SELECT MAX(id) FROM "{safe}"), 1), '  # nosec B608
                    f'(SELECT MAX(id) FROM "{safe}") IS NOT NULL)'
                )
                conn.execute(text(stmt), {"seq": seq})


def _run_alembic_upgrade(target_url: str) -> None:
    cfg = _alembic_config()
    cfg.set_main_option("sqlalchemy.url", normalize_database_url(target_url))
    cfg.attributes["explicit_url"] = True
    command.upgrade(cfg, "head")


def copy_database(source_url: str, target_url: str, batch_size: int = 1000) -> dict:
    src_norm = normalize_database_url(source_url)
    dst_norm = normalize_database_url(target_url)
    if src_norm == dst_norm:
        raise ValueError("source and target must differ")

    step = max(1, int(batch_size or 1000))
    src, dst = _engine(src_norm), _engine(dst_norm)
    try:
        existing = set(inspect(dst).get_table_names())
        if existing:
            nonempty = [
                t.name
                for t in Base.metadata.sorted_tables
                if t.name in existing and _count(dst, t) > 0
            ]
            if nonempty:
                raise RuntimeError(f"target is not empty: {', '.join(nonempty[:5])}")

        _run_alembic_upgrade(dst_norm)
        copied: list[tuple[str, int]] = []
        try:
            with src.connect() as sc, dst.begin() as dc:
                for table in Base.metadata.sorted_tables:
                    total_rows = 0
                    res = sc.execution_options(stream_results=True).execute(select(table))
                    try:
                        while True:
                            chunk = res.fetchmany(step)
                            if not chunk:
                                break
                            dc.execute(table.insert(), [_raw_map(table, r) for r in chunk])
                            total_rows += len(chunk)
                    finally:
                        res.close()
                    copied.append((table.name, total_rows))

            _advance_sequences(dst)
            report = verify_database(src_norm, dst_norm, batch_size=step)
            if not report["ok"]:
                _delete_all(dst)
                raise RuntimeError("verification failed; copied rows removed")
            report["copied"] = dict(copied)
            return report
        except Exception:
            _delete_all(dst)
            raise
    finally:
        src.dispose()
        dst.dispose()


def rollback(target_url: str, confirm: bool = False) -> dict:
    if not confirm:
        raise RuntimeError("rollback deletes every row in the target; pass --confirm")
    eng = _engine(target_url)
    try:
        _delete_all(eng)
        return {"ok": True, "action": "deleted all rows", "dialect": eng.dialect.name}
    finally:
        eng.dispose()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Borelia database copy/verify/rollback")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("copy", "verify"):
        q = sub.add_parser(name)
        q.add_argument("--source", required=True)
        q.add_argument("--target", required=True)
        if name == "copy":
            q.add_argument("--batch-size", type=int, default=1000)
    r = sub.add_parser("rollback")
    r.add_argument("--target", required=True)
    r.add_argument("--confirm", action="store_true")
    args = p.parse_args(argv)
    try:
        if args.command == "copy":
            result = copy_database(args.source, args.target, args.batch_size)
        elif args.command == "verify":
            result = verify_database(args.source, args.target)
        else:
            result = rollback(args.target, args.confirm)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
