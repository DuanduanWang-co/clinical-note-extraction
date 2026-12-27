"""用 SQLite 保存病历、任务进度、抽取结果和使用者。

同一时间只允许一个服务执行任务（见 claim）：否则误开第二个服务时，它会把正在执行的任务当成
上次中断留下的，并重复执行排队中的任务（重复付费）。管理命令不执行任务，可以同时打开数据库。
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
Role = Literal["user", "reviewer"]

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
    """
    CREATE TABLE users (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        role TEXT NOT NULL CHECK (role IN ('user', 'reviewer')),
        key_hash TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        disabled_at TEXT
    );
    ALTER TABLE extractions ADD COLUMN owner_id INTEGER REFERENCES users (id);
    """,
]


class StoreError(RuntimeError):
    """数据库无法打开，或操作的对象不存在。"""


@dataclass(frozen=True)
class User:
    id: int
    name: str
    role: Role
    disabled_at: datetime | None = None


@dataclass(frozen=True)
class Job:
    id: str
    note: str = field(repr=False)  # 不出现在日志和报错里
    language: str
    status: JobStatus
    created_at: datetime
    owner_id: int | None = None               # 加入鉴权之前提交的没有归属
    owner_name: str | None = None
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


def to_user(row: sqlite3.Row) -> User:
    return User(row["id"], row["name"], row["role"], when(row["disabled_at"]))


def to_checked(row: sqlite3.Row) -> CheckedItem:
    item = Item(**{name: row[name] for name in Item.model_fields})
    return CheckedItem(item, row["verdict"], row["origin"], row["original_name"])


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = Lock()  # 多个线程共用一个连接，每次只让一个线程使用
        self.path = path
        self.owner: sqlite3.Connection | None = None
        self.db = sqlite3.connect(path, timeout=5, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys = ON")
            self._migrate(path)
        except BaseException:
            self.close()
            raise

    def claim(self) -> None:
        """声明由本进程执行任务。用旁边的 .lock 文件占位，关闭或进程退出（包括崩溃）时自动释放。"""
        owner = sqlite3.connect(f"{self.path}.lock", timeout=0, isolation_level=None, check_same_thread=False)
        try:
            owner.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as error:
            owner.close()
            raise StoreError(f"数据库 {self.path} 正被另一个服务使用，请先关闭它") from error
        self.owner = owner

    def close(self) -> None:
        with self.lock:
            self.db.close()
            if self.owner:
                self.owner.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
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

    def add(self, note: str, language: str, owner_id: int | None) -> str:
        job_id = str(uuid4())
        with self._transaction() as db:
            db.execute("INSERT INTO extractions (id, note, language, owner_id, status, created_at) "
                       "VALUES (?, ?, ?, ?, 'queued', ?)", (job_id, note, language, owner_id, now()))
        return job_id

    def get(self, job_id: str) -> Job | None:
        with self._transaction() as db:
            row = db.execute("SELECT e.*, u.name AS owner_name FROM extractions e "
                             "LEFT JOIN users u ON u.id = e.owner_id WHERE e.id = ?", (job_id,)).fetchone()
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
                   created_at=datetime.fromisoformat(row["created_at"]), owner_id=row["owner_id"],
                   owner_name=row["owner_name"], started_at=when(row["started_at"]),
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

    def add_user(self, name: str, role: Role, key_hash: str) -> None:
        if not name.strip():
            raise StoreError("名称不能为空")
        try:
            with self._transaction() as db:
                db.execute("INSERT INTO users (name, role, key_hash, created_at) VALUES (?, ?, ?, ?)",
                           (name, role, key_hash, now()))
        except sqlite3.IntegrityError as error:
            raise StoreError(f"{name} 已经存在，换密钥请用 rotate") from error

    def set_key(self, name: str, key_hash: str) -> None:
        """换密钥，归属不变；已停用的重新启用。"""
        self._change_user(name, "UPDATE users SET key_hash = ?, disabled_at = NULL WHERE name = ?", key_hash)

    def disable_user(self, name: str) -> None:
        self._change_user(name, "UPDATE users SET disabled_at = ? WHERE name = ?", now())

    def _change_user(self, name: str, statement: str, value: str) -> None:
        with self._transaction() as db:
            if db.execute(statement, (value, name)).rowcount == 0:
                raise StoreError(f"没有名为 {name} 的使用者")

    def users(self) -> list[User]:
        with self._transaction() as db:
            return [to_user(row) for row in db.execute("SELECT * FROM users ORDER BY id")]

    def find_user(self, key_hash: str) -> User | None:
        """按密钥哈希查找，已停用的视为不存在。"""
        with self._transaction() as db:
            row = db.execute("SELECT * FROM users WHERE key_hash = ? AND disabled_at IS NULL",
                             (key_hash,)).fetchone()
        return to_user(row) if row else None
