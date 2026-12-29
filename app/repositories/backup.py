"""Backs up and restores the database file. Backups contain notes in plain text."""
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from app.repositories.store import MIGRATIONS, Store, StoreError, claim


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def verify_copy(path: Path) -> None:
    try:
        with closing(sqlite3.connect(path)) as db:
            intact = db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            version = db.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.DatabaseError as error:
        raise StoreError(f"{path} is not a readable database") from error
    if not intact:
        raise StoreError(f"{path} is damaged")
    if not 1 <= version <= len(MIGRATIONS):
        raise StoreError(f"{path} was not created by this or an earlier version of this program")


def backup(path: Path, folder: Path, keep: int) -> Path:
    """Copy the database, also while the service runs, and keep only the newest copies."""
    if not path.exists():
        raise StoreError(f"There is no database at {path}")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"app-{stamp()}.db"
    partial = target.with_suffix(".partial")  # never mistaken for a finished backup
    try:
        with closing(sqlite3.connect(path, timeout=30)) as source, closing(sqlite3.connect(partial)) as copy:
            source.backup(copy)
        verify_copy(partial)
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    for old in sorted(folder.glob("app-*Z.db"))[:-keep]:
        old.unlink()
    return target


def restore(source: Path, path: Path) -> Path | None:
    """Replace the database. The service must be stopped. Returns where the previous one was moved, if any."""
    if not source.is_file():
        raise StoreError(f"There is no backup at {source}")
    verify_copy(source)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(claim(path)):
        incoming = path.with_name(f"{path.name}.incoming")
        shutil.copyfile(source, incoming)
        previous = None
        if path.exists():
            previous = path.with_name(f"{path.name}.before-restore-{stamp()}")
            os.replace(path, previous)
        # A leftover journal belongs to the old file; SQLite would apply it to the restored one
        journal = path.with_name(f"{path.name}-journal")
        if journal.exists():
            os.replace(journal, f"{previous or path}-journal")
        os.replace(incoming, path)
        with closing(Store(path)) as store:
            # These may have finished after the backup was made, so do not pay for them again
            store.fail_unfinished("Restored from a backup before this job finished. Please submit it again.")
    return previous
