"""Database location, connections and migrations."""
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app, g

MIGRATIONS = Path(__file__).parent / "migrations"


def default_data_dir() -> Path:
    """A predictable per-user folder, outside the source code."""
    if os.environ.get("CT_DATA_DIR"):
        return Path(os.environ["CT_DATA_DIR"]).expanduser().resolve()
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming"
        return Path(base) / "ContributionTracker"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ContributionTracker"
    return Path.home() / ".local" / "share" / "contribution-tracker"


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def connect(path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def migrate(path) -> None:
    """Apply each numbered SQL file once. Existing data is never reset."""
    connection = connect(path)
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        for script in sorted(MIGRATIONS.glob("*.sql")):
            number = int(script.name.split("_")[0])
            if number > version:
                connection.executescript(
                    f"BEGIN;\n{script.read_text(encoding='utf-8')}\n"
                    f"PRAGMA user_version = {number};\nCOMMIT;"
                )
    finally:
        connection.close()


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_error=None) -> None:
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()   # anything not committed is rolled back


def query(sql, params=()):
    return get_db().execute(sql, params).fetchall()


def one(sql, params=()):
    return get_db().execute(sql, params).fetchone()


def insert(table, **values) -> int:
    # table and column names come from our own code, never from the browser
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    cursor = get_db().execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", list(values.values()))
    return cursor.lastrowid


def update(table, row_id, **values) -> None:
    assignments = ", ".join(f"{column} = ?" for column in values)
    get_db().execute(f"UPDATE {table} SET {assignments} WHERE id = ?", [*values.values(), row_id])


def get_setting(key, default=""):
    row = one("SELECT value FROM settings WHERE key = ?", (key,))
    return row["value"] if row else default


def set_setting(key, value) -> None:
    get_db().execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )
