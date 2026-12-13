"""Safe backup and restore using SQLite's online backup API (not a raw file copy)."""
import sqlite3
from datetime import datetime
from pathlib import Path


def _copy(source: Path, target: Path) -> None:
    from_db, to_db = sqlite3.connect(source), sqlite3.connect(target)
    try:
        from_db.backup(to_db)
    finally:
        from_db.close()
        to_db.close()


def create_backup(database: Path, folder: Path, prefix="backup") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{prefix}-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
    _copy(database, path)
    return path


def validate(path: Path) -> None:
    if not path.is_file():
        raise ValueError(f"No such file: {path}")
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        ok = connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    except sqlite3.DatabaseError:
        raise ValueError("That file is not a readable database.")
    finally:
        connection.close()
    if not ok or not {"users", "projects", "contributions", "project_members"} <= tables:
        raise ValueError("That file is not a healthy Contribution Tracker backup.")


def restore(backup_file: Path, database: Path) -> Path:
    """Replace the current data with a backup. Returns a safety copy of what was there."""
    validate(backup_file)
    safety = create_backup(database, database.parent / "backups", "before-restore")
    _copy(backup_file, database)
    return safety
