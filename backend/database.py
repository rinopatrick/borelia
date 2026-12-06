"""Database setup with SQLite default and opt-in PostgreSQL.

`BORELIA_DATABASE_URL` wins over `BORELIA_DB_PATH`. PostgreSQL URLs use the
`postgresql+psycopg://` driver. File-backed state (snapshots, metrics, jobs,
locks) intentionally remains on disk in both modes.
"""
import os

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, declarative_base


def normalize_database_url(url: str) -> str:
    """Normalize PostgreSQL URLs to use psycopg v3 (`postgresql+psycopg://`)."""
    raw = (url or "").strip()
    if raw.startswith("postgres://"):
        return "postgresql+psycopg://" + raw[len("postgres://"):]
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://"):]
    return raw


_backend_dir = os.path.dirname(os.path.abspath(__file__))
_db_path = os.environ.get("BORELIA_DB_PATH") or os.path.join(_backend_dir, "borelia.db")

if os.environ.get("BORELIA_DATABASE_URL"):
    SQLALCHEMY_DATABASE_URL = normalize_database_url(os.environ["BORELIA_DATABASE_URL"])
else:
    _db_parent = os.path.dirname(os.path.abspath(_db_path))
    if _db_parent:
        os.makedirs(_db_parent, exist_ok=True)
    SQLALCHEMY_DATABASE_URL = f"sqlite:///{_db_path}"

DATABASE_DIALECT = "postgresql" if SQLALCHEMY_DATABASE_URL.startswith("postgresql") else "sqlite"

if DATABASE_DIALECT == "sqlite":
    engine = create_engine(
        SQLALCHEMY_DATABASE_URL,
        connect_args={"check_same_thread": False, "timeout": 15},
        echo=False,
    )

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _connection_record):
        # WAL lets readers proceed while a writer holds the database, busy timeout
        # makes concurrent writers wait, and foreign_keys enforces relational cascades.
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=15000")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()
else:
    engine = create_engine(
        SQLALCHEMY_DATABASE_URL,
        pool_pre_ping=True,
        pool_size=int(os.environ.get("BORELIA_DB_POOL_SIZE", "5") or 5),
        max_overflow=int(os.environ.get("BORELIA_DB_MAX_OVERFLOW", "10") or 10),
        pool_recycle=int(os.environ.get("BORELIA_DB_POOL_RECYCLE", "1800") or 1800),
        pool_timeout=int(os.environ.get("BORELIA_DB_POOL_TIMEOUT", "30") or 30),
        connect_args={
            "connect_timeout": int(os.environ.get("BORELIA_DB_CONNECT_TIMEOUT", "10") or 10)
        },
        echo=False,
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
