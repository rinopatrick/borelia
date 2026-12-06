#!/usr/bin/env python3
"""Backup and restore drill for Borelia (SQLite or PostgreSQL) and artifacts.

For SQLite, the drill copies the database through SQLite's backup API, copies
the artifact tree, writes a SHA-256 manifest, then restores both into a scratch
directory and verifies every hash and row count against the frozen backup
snapshot. For PostgreSQL, it invokes pg_dump/pg_restore and verifies the dump
TOC (plus row counts when a restore target database URL is configured).
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any


def _read_secret(name: str) -> str:
    file_path = (os.getenv(f"{name}_FILE") or "").strip()
    if file_path:
        try:
            return Path(file_path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError(f"cannot read {name}_FILE ({file_path}): {exc}") from exc
    return (os.getenv(name) or "").strip()


def _libpq_url(url: str) -> str:
    raw = (url or "").strip()
    if raw.startswith("postgres://"):
        return "postgresql://" + raw[len("postgres://"):]
    if raw.startswith("postgresql+") and "://" in raw:
        return "postgresql://" + raw.split("://", 1)[1]
    return raw


def _sqlalchemy_pg_url(url: str) -> str:
    raw = (url or "").strip()
    if raw.startswith("postgres://"):
        return "postgresql+psycopg://" + raw[len("postgres://"):]
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://"):]
    return raw


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def backup_sqlite(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        destination.unlink()
    src = sqlite3.connect(str(source))
    try:
        dst = sqlite3.connect(str(destination))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def table_counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(str(path))
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        tables = [row[0] for row in cur.fetchall()]
        counts: dict[str, int] = {}
        for table in tables:
            safe = table.replace('"', '""')
            # Table names are read from sqlite_master.
            cur.execute(f'SELECT COUNT(*) FROM "{safe}"')  # nosec B608
            counts[table] = int(cur.fetchone()[0])
        return counts
    finally:
        conn.close()


def pg_table_counts(database_url: str) -> dict[str, int]:
    from sqlalchemy import create_engine, text

    eng = create_engine(_sqlalchemy_pg_url(database_url), pool_pre_ping=True)
    try:
        with eng.connect() as conn:
            tables = [
                str(r[0])
                for r in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
                ).fetchall()
            ]
            counts: dict[str, int] = {}
            for table in tables:
                safe = table.replace('"', '""')
                # Table names are read from pg_tables (public schema).
                counts[table] = int(conn.execute(text(f'SELECT COUNT(*) FROM "{safe}"')).scalar() or 0)  # nosec B608
            return counts
    finally:
        eng.dispose()


def integrity_ok(path: Path) -> bool:
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return bool(row and str(row[0]).lower() == "ok")
    finally:
        conn.close()


def copy_tree(source: Path, destination: Path) -> list[Path]:
    copied: list[Path] = []
    if not source.exists():
        return copied
    for item in sorted(source.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(source)
        target = destination / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        copied.append(rel)
    return copied


def report_hashes_match(backup: Path, restore: Path) -> bool:
    return sha256_file(backup) == sha256_file(restore)


def build_manifest(entries: dict[str, Path]) -> dict[str, Any]:
    files: dict[str, Any] = {}
    for logical_name, path in sorted(entries.items()):
        if path.is_file():
            files[logical_name] = {
                "sha256": sha256_file(path),
                "bytes": path.stat().st_size,
            }
    return {"files": files, "file_count": len(files)}


def verify_manifest(root: Path, manifest: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    expected = manifest.get("files") or {}
    for rel, entry in expected.items():
        target = root / rel
        if not target.exists():
            problems.append(f"missing: {rel}")
            continue
        actual = sha256_file(target)
        if actual != entry.get("sha256"):
            problems.append(f"hash mismatch: {rel}")
    return problems


def sign_report(report: dict[str, Any], signature_path: Path) -> dict[str, Any]:
    report_bytes = json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    report_sha256 = hashlib.sha256(report_bytes).hexdigest()
    signing_key = _read_secret("BACKUP_DRILL_SIGNING_KEY")
    signing_kid = (os.getenv("BACKUP_DRILL_SIGNING_KID") or "backup-drill").strip() or "backup-drill"
    payload = {
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
        "report_path": str(signature_path).replace("report.signature.json", "report.json"),
        "report_sha256": report_sha256,
        "signature_alg": None,
        "signature_kid": None,
        "signature": None,
        "retention_days": int(os.getenv("BACKUP_DRILL_RETENTION_DAYS", "30") or 30),
    }
    if signing_key:
        payload["signature_alg"] = "hmac-sha256"
        payload["signature_kid"] = signing_kid
        payload["signature"] = hmac.new(
            signing_key.encode("utf-8"), report_sha256.encode("utf-8"), hashlib.sha256
        ).hexdigest()
    signature_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def _write_canonical_report(out_dir: Path, report: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    report_path = out_dir / "report.json"
    # Compact canonical JSON ensures raw file bytes match the canonical SHA-256 verified by ops.
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )
    signature = sign_report(report, out_dir / "report.signature.json")
    print(json.dumps({"report": report, "signature": signature}, ensure_ascii=False))
    print(f"Backup drill report: {report_path}")
    print(f"Backup drill signature: {out_dir / 'report.signature.json'}")
    return report_path, signature


def run_drill(db_path: Path, artifact_dir: Path | None) -> dict[str, Any]:
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path("artifacts") / "backup-drill" / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    backup_db = out_dir / "borelia.db.backup"
    backup_artifacts = out_dir / "artifacts.backup"
    restore_dir = out_dir / "restore"
    restore_db = restore_dir / "borelia.db"
    restore_artifacts = restore_dir / "artifacts"

    backup_sqlite(db_path, backup_db)
    artifact_files = copy_tree(artifact_dir, backup_artifacts) if artifact_dir else []

    manifest_entries: dict[str, Path] = {"borelia.db": backup_db}
    if artifact_dir:
        for rel in artifact_files:
            manifest_entries[f"artifacts/{rel.as_posix()}"] = backup_artifacts / rel
    manifest = build_manifest(manifest_entries)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Restore into a scratch directory and verify against the frozen backup snapshot.
    restore_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(backup_db, restore_db)
    if artifact_dir:
        copy_tree(backup_artifacts, restore_artifacts)

    original_counts = table_counts(backup_db)
    restore_counts = table_counts(restore_db)
    restore_integrity = integrity_ok(restore_db)
    artifact_problems = verify_manifest(restore_dir, manifest)

    report = {
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
        "dialect": "sqlite",
        "db_path": str(db_path),
        "artifact_dir": str(artifact_dir) if artifact_dir else "",
        "backup_db": str(backup_db),
        "restore_db": str(restore_db),
        "hashes": {
            "original": sha256_file(db_path),
            "backup": sha256_file(backup_db),
            "restore": sha256_file(restore_db),
            "backup_restore_match": sha256_file(backup_db) == sha256_file(restore_db),
        },
        "row_counts": {
            "original": original_counts,
            "restore": restore_counts,
            "match": original_counts == restore_counts,
            "snapshot_source": "backup",
        },
        "integrity": {"restore": restore_integrity},
        "artifacts": {
            "file_count": len(artifact_files),
            "manifest_file_count": manifest["file_count"],
            "problems": artifact_problems,
            "ok": not artifact_problems,
        },
        "ok": bool(
            original_counts == restore_counts
            and restore_integrity
            and not artifact_problems
            and report_hashes_match(backup_db, restore_db)
        ),
    }
    _write_canonical_report(out_dir, report)
    return report


def run_pg_drill(
    database_url: str,
    artifact_dir: Path | None,
    *,
    pg_dump_bin: str = "pg_dump",
    pg_restore_bin: str = "pg_restore",
    restore_database_url: str | None = None,
) -> dict[str, Any]:
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path("artifacts") / "backup-drill" / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    dump_path = out_dir / "borelia.pg.dump"
    backup_artifacts = out_dir / "artifacts.backup"
    restore_dir = out_dir / "restore"
    restore_artifacts = restore_dir / "artifacts"

    dump_proc = subprocess.run(
        [pg_dump_bin, "--format=custom", "--file", str(dump_path), _libpq_url(database_url)],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    dump_ok = dump_proc.returncode == 0 and dump_path.is_file() and dump_path.stat().st_size > 0

    artifact_files = copy_tree(artifact_dir, backup_artifacts) if artifact_dir else []
    manifest_entries: dict[str, Path] = {}
    if dump_path.is_file():
        manifest_entries["borelia.pg.dump"] = dump_path
    if artifact_dir:
        for rel in artifact_files:
            manifest_entries[f"artifacts/{rel.as_posix()}"] = backup_artifacts / rel
    manifest = build_manifest(manifest_entries)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    restore_dir.mkdir(parents=True, exist_ok=True)
    if dump_path.is_file():
        shutil.copy2(dump_path, restore_dir / "borelia.pg.dump")
    if artifact_dir:
        copy_tree(backup_artifacts, restore_artifacts)

    toc_entries = 0
    toc_ok = False
    if dump_ok:
        toc_proc = subprocess.run(
            [pg_restore_bin, "--list", str(dump_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        toc_lines = [
            ln for ln in (toc_proc.stdout or "").splitlines() if ln.strip() and not ln.strip().startswith(";")
        ]
        toc_entries = len(toc_lines)
        toc_ok = toc_proc.returncode == 0 and toc_entries > 0

    target_restore_url = (restore_database_url or os.getenv("BACKUP_DRILL_PG_RESTORE_URL") or "").strip()
    original_counts = pg_table_counts(database_url)
    restore_counts: dict[str, int] | None = None
    restore_ok = toc_ok
    counts_match = True

    if dump_ok and toc_ok and target_restore_url:
        rest_proc = subprocess.run(
            [
                pg_restore_bin,
                "--clean",
                "--if-exists",
                "--dbname",
                _libpq_url(target_restore_url),
                str(dump_path),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        restore_counts = pg_table_counts(target_restore_url)
        counts_match = original_counts == restore_counts
        restore_ok = rest_proc.returncode == 0 and counts_match

    artifact_problems = verify_manifest(restore_dir, manifest)
    report = {
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
        "dialect": "postgresql",
        "artifact_dir": str(artifact_dir) if artifact_dir else "",
        "backup_dump": str(dump_path),
        "hashes": {
            "backup": sha256_file(dump_path) if dump_path.is_file() else "",
        },
        "toc_entries": toc_entries,
        "row_counts": {
            "original": original_counts,
            "restore": restore_counts,
            "match": counts_match,
            "snapshot_source": "database",
        },
        "integrity": {"restore": restore_ok},
        "artifacts": {
            "file_count": len(artifact_files),
            "manifest_file_count": manifest["file_count"],
            "problems": artifact_problems,
            "ok": not artifact_problems,
        },
        "ok": bool(dump_ok and toc_ok and restore_ok and counts_match and not artifact_problems),
    }
    _write_canonical_report(out_dir, report)
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("db_path", nargs="?", default="")
    parser.add_argument("artifact_dir", nargs="?", default="")
    parser.add_argument("--database-url", default="")
    parser.add_argument("--restore-database-url", default="")
    args = parser.parse_args()

    artifact_dir = Path(args.artifact_dir) if args.artifact_dir else None
    db_url = (args.database_url or os.getenv("BORELIA_DATABASE_URL") or "").strip()
    if db_url.startswith(("postgres://", "postgresql://", "postgresql+")) and not args.db_path:
        report = run_pg_drill(db_url, artifact_dir, restore_database_url=args.restore_database_url or None)
        return 0 if report["ok"] else 1

    db_path = Path(args.db_path or os.getenv("BORELIA_DB_PATH") or "backend/data/borelia.db")
    if not db_path.is_file():
        print(f"Database file not found: {db_path}", flush=True)
        return 1
    report = run_drill(db_path, artifact_dir)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
