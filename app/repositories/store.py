"""用 SQLite 保存病历、任务进度和抽取结果。

同一时间只允许一个进程打开数据库：否则误开第二个服务时，它会把正在执行的任务当成
上次中断留下的，并重复执行排队中的任务（重复付费）。
"""
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import uuid4

from app.schema import Item
from app.workflows.extraction import CheckedItem, ExtractionResult

JobStatus = Literal["queued", "running", "succeeded", "failed"]

# 表结构的历次变更，按顺序执行。已发布的不要改，要改表就在末尾追加一段
MIGRATIONS = [
    """
    CREATE TABLE extractions (
        seq INTEGER PRIMARY KEY,
        id TEXT NOT NULL UNIQUE,
        note TEXT NOT NULL,
        language TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT,
        error TEXT,
        model TEXT,
        prompts TEXT,
        notices TEXT,
        calls INTEGER,
        prompt_tokens INTEGER,
        completion_tokens INTEGER
    );
    CREATE INDEX extractions_status ON extractions (status);
    CREATE TABLE items (
        id INTEGER PRIMARY KEY,
        extraction_id TEXT NOT NULL REFERENCES extractions (id) ON DELETE CASCADE,
        dropped INTEGER NOT NULL,
        category TEXT NOT NULL,
        name TEXT NOT NULL,
        detail TEXT NOT NULL,
        status TEXT NOT NULL,
        evidence TEXT NOT NULL,
        verdict TEXT NOT NULL,
        origin TEXT NOT NULL,
        original_name TEXT
    );
    CREATE INDEX items_extraction ON items (extraction_id);
    """,
]


class StoreError(RuntimeError):
    """数据库无法打开。"""


@dataclass(frozen=True)
class Job:
    id: str
    note: str = field(repr=False)  # 不出现在日志和报错里
    language: str
    status: JobStatus
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    model: str | None = None                  # 实际执行时用的模型和提示词版本，便于追溯
    prompts: dict[str, str] | None = None
    result: ExtractionResult | None = None


def now() -> str:
    return datetime.now(UTC).isoformat()


def when(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def to_checked(row: sqlite3.Row) -> CheckedItem:
    item = Item(**{name: row[name] for name in Item.model_fields})
    return CheckedItem(item, row["verdict"], row["origin"], row["original_name"])


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = Lock()  # 多个线程共用一个连接，每次只让一个线程使用
        self.db = sqlite3.connect(path, timeout=1, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys = ON")
            self.db.execute("PRAGMA locking_mode = EXCLUSIVE")  # 一直占用到关闭或进程退出
            self._migrate(path)
        except sqlite3.OperationalError as error:
            self.close()
            if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                raise StoreError(f"数据库 {path} 正被另一个程序使用，请先关闭已经运行的服务") from error
            raise
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        with self.lock:
            self.db.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            self.db.execute("BEGIN EXCLUSIVE")
            try:
                yield self.db
                self.db.execute("COMMIT")
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise

    def _migrate(self, path: Path) -> None:
        with self._transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise StoreError(f"数据库 {path} 由更新版本的程序创建，当前程序无法使用")
            for script in MIGRATIONS[version:]:
                for statement in script.split(";"):  # executescript 会提前提交事务，所以逐句执行
                    db.execute(statement)
            db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")

    def add(self, note: str, language: str) -> str:
        job_id = str(uuid4())
        with self._transaction() as db:
            db.execute("INSERT INTO extractions (id, note, language, status, created_at) "
                       "VALUES (?, ?, ?, 'queued', ?)", (job_id, note, language, now()))
        return job_id

    def get(self, job_id: str) -> Job | None:
        with self._transaction() as db:
            row = db.execute("SELECT * FROM extractions WHERE id = ?", (job_id,)).fetchone()
            items = db.execute("SELECT * FROM items WHERE extraction_id = ? ORDER BY id",
                               (job_id,)).fetchall()
        if row is None:
            return None
        result = None
        if row["status"] == "succeeded":
            result = ExtractionResult(
                items=[to_checked(i) for i in items if not i["dropped"]],
                dropped=[to_checked(i) for i in items if i["dropped"]],
                notices=json.loads(row["notices"]), calls=row["calls"],
                prompt_tokens=row["prompt_tokens"], completion_tokens=row["completion_tokens"])
        return Job(id=row["id"], note=row["note"], language=row["language"], status=row["status"],
                   created_at=datetime.fromisoformat(row["created_at"]), started_at=when(row["started_at"]),
                   finished_at=when(row["finished_at"]), error=row["error"], model=row["model"],
                   prompts=json.loads(row["prompts"]) if row["prompts"] else None, result=result)

    def queued(self) -> list[str]:
        """排队中的任务编号，先提交的在前。"""
        with self._transaction() as db:
            rows = db.execute("SELECT id FROM extractions WHERE status = 'queued' ORDER BY seq").fetchall()
        return [row["id"] for row in rows]

    def start(self, job_id: str, model: str, prompts: dict[str, str]) -> None:
        with self._transaction() as db:
            db.execute("UPDATE extractions SET status = 'running', started_at = ?, model = ?, prompts = ? "
                       "WHERE id = ?", (now(), model, json.dumps(prompts), job_id))

    def succeed(self, job_id: str, result: ExtractionResult) -> None:
        """结果和状态一起写入，不会出现只写了一半的情况。"""
        rows = [(job_id, dropped, i.category, i.name, i.detail, i.status, i.evidence,
                 checked.verdict, checked.origin, checked.original_name)
                for dropped, group in ((False, result.items), (True, result.dropped))
                for checked in group for i in (checked.item,)]
        with self._transaction() as db:
            db.executemany("INSERT INTO items (extraction_id, dropped, category, name, detail, status, "
                           "evidence, verdict, origin, original_name) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            db.execute("UPDATE extractions SET status = 'succeeded', finished_at = ?, notices = ?, "
                       "calls = ?, prompt_tokens = ?, completion_tokens = ? WHERE id = ?",
                       (now(), json.dumps(result.notices, ensure_ascii=False), result.calls,
                        result.prompt_tokens, result.completion_tokens, job_id))

    def fail(self, job_id: str, error: str) -> None:
        with self._transaction() as db:
            db.execute("UPDATE extractions SET status = 'failed', finished_at = ?, error = ? WHERE id = ?",
                       (now(), error, job_id))

    def fail_running(self, error: str) -> None:
        """把所有执行中的任务标为失败。只在启动时用，那时它们必定是上次中断留下的。"""
        with self._transaction() as db:
            db.execute("UPDATE extractions SET status = 'failed', finished_at = ?, error = ? "
                       "WHERE status = 'running'", (now(), error))
