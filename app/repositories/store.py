"""Stores notes, job progress, results and users in SQLite.

Only one service may run jobs at a time (see claim). Otherwise a second service started by mistake would
treat running jobs as interrupted and run queued jobs twice, paying twice. Management commands do not run
jobs, so they can open the database at the same time.
"""
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import uuid4

from app.repositories.codes import Candidate
from app.schema import Item
from app.services.answering import NoteItems
from app.services.coding import Suggestion
from app.services.verification import normalize
from app.workflows.extraction import CheckedItem, ExtractionResult

JobStatus = Literal["queued", "running", "succeeded", "failed"]
Role = Literal["user", "reviewer"]
Action = Literal["confirm", "edit", "remove", "reset", "add", "complete", "code"]
CodeState = Literal["none", "suggested", "confirmed", "cleared"]
State = Literal["pending", "auto", "confirmed", "edited", "removed", "added", "dropped"]
STATES: dict[Action, State] = {"confirm": "confirmed", "edit": "edited", "remove": "removed", "add": "added"}

# Items still waiting for a decision: flagged by the checks and not decided (or the decision was undone)
PENDING = """
    SELECT COUNT(*) FROM items i
    WHERE i.extraction_id = e.id AND i.dropped = 0 AND i.origin != 'human'
      AND (i.verdict != 'verified' OR i.origin = 'recall')
      AND COALESCE((SELECT r.action FROM reviews r WHERE r.item_id = i.id ORDER BY r.id DESC LIMIT 1),
                   'reset') = 'reset'
"""
# Any change after signing off reopens the review
COMPLETE = """
    COALESCE((SELECT r.action FROM reviews r WHERE r.extraction_id = e.id ORDER BY r.id DESC LIMIT 1), '')
    = 'complete' AND NOT EXISTS (
        SELECT 1 FROM code_reviews c WHERE c.extraction_id = e.id AND c.after_review =
            (SELECT MAX(r.id) FROM reviews r WHERE r.extraction_id = e.id))
"""

# Schema changes, applied in order. Never edit a released one; append a new one to change a table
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
    "ALTER TABLE extractions DROP COLUMN language",
    """
    CREATE TABLE reviews (
        id INTEGER PRIMARY KEY,
        extraction_id TEXT NOT NULL REFERENCES extractions (id) ON DELETE CASCADE,
        item_id INTEGER REFERENCES items (id) ON DELETE CASCADE,
        reviewer_id INTEGER NOT NULL REFERENCES users (id),
        action TEXT NOT NULL CHECK (action IN ('confirm', 'edit', 'remove', 'reset', 'add', 'complete')),
        content TEXT,
        created_at TEXT NOT NULL
    );
    CREATE INDEX reviews_extraction ON reviews (extraction_id);
    CREATE INDEX reviews_item ON reviews (item_id);
    """,
    """
    ALTER TABLE extractions ADD COLUMN model_id TEXT;
    ALTER TABLE extractions ADD COLUMN own_key INTEGER NOT NULL DEFAULT 0
    """,
    """
    CREATE TABLE questions (
        id INTEGER PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users (id),
        own_key INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        model TEXT,
        prompt_tokens INTEGER,
        completion_tokens INTEGER
    );
    CREATE INDEX questions_user ON questions (user_id, created_at);
    CREATE INDEX extractions_owner ON extractions (owner_id, created_at)
    """,
    """
    ALTER TABLE items ADD COLUMN coding TEXT;
    ALTER TABLE extractions ADD COLUMN code_notice TEXT;
    CREATE TABLE code_reviews (
        id INTEGER PRIMARY KEY,
        extraction_id TEXT NOT NULL REFERENCES extractions (id) ON DELETE CASCADE,
        item_id INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
        reviewer_id INTEGER NOT NULL REFERENCES users (id),
        name TEXT NOT NULL,
        code TEXT,
        after_review INTEGER NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX code_reviews_extraction ON code_reviews (extraction_id)
    """,
]


class StoreError(RuntimeError):
    """The database cannot be opened, or the target does not exist."""


@dataclass(frozen=True)
class User:
    id: int
    name: str
    role: Role
    disabled_at: datetime | None = None


@dataclass(frozen=True)
class Job:
    id: str
    note: str = field(repr=False)  # kept out of logs and error messages
    status: JobStatus
    created_at: datetime
    owner_id: int | None = None               # none if submitted before keys existed
    owner_name: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    model: str | None = None                  # model and prompt versions actually used, for traceability
    prompts: dict[str, str] | None = None
    result: ExtractionResult | None = None
    model_id: str | None = None               # model asked for, None for the default
    own_key: bool = False                     # the key itself is never stored


@dataclass(frozen=True)
class Review:
    """One reviewer action. Actions are only ever added, never changed, so they form the history."""
    item_id: int | None
    action: Action
    reviewer: str
    created_at: datetime
    content: Item | None = None  # the item as edited or added
    code: Candidate | None = None  # for the action "code"; None means the item should have no code
    name: str | None = None        # for the action "code": the item's name at that time


@dataclass(frozen=True)
class StoredItem:
    """The model's item, which never changes, plus the latest decision about it."""
    id: int
    checked: CheckedItem
    dropped: bool
    review: Review | None = None
    code_review: Review | None = None

    @property
    def coding(self) -> tuple[CodeState, Candidate | None]:
        """A code belongs to the name it was given for, so renaming the item discards it."""
        def same(name: str) -> bool:
            return normalize(name) == normalize(self.current.name)

        if self.code_review and same(self.code_review.name):
            return ("confirmed" if self.code_review.code else "cleared"), self.code_review.code
        suggested = self.checked.coding.chosen if self.checked.coding else None
        if suggested and same(self.checked.item.name):
            return "suggested", suggested
        return "none", None

    @property
    def state(self) -> State:
        if self.review and self.review.action != "reset":
            return STATES[self.review.action]
        if self.dropped:
            return "dropped"
        if self.checked.origin == "human":
            return "added"
        return "pending" if self.checked.needs_review else "auto"

    @property
    def current(self) -> Item:
        return self.review.content if self.state == "edited" else self.checked.item


@dataclass(frozen=True)
class Summary:
    id: str
    status: JobStatus
    owner_name: str | None
    created_at: datetime
    excerpt: str = field(repr=False)
    found: list[Item] = field(repr=False)  # current items, without dropped and removed ones
    pending: int
    complete: bool


@dataclass(frozen=True)
class Usage:
    """What one user used, with shared and own keys."""
    name: str
    notes: int
    questions: int
    prompt_tokens: int
    completion_tokens: int


def now() -> str:
    return datetime.now(UTC).isoformat()


def today() -> str:
    """Start of the current UTC day, comparable with stored times."""
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def when(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def to_user(row: sqlite3.Row) -> User:
    return User(row["id"], row["name"], row["role"], when(row["disabled_at"]))


def to_checked(row: sqlite3.Row) -> CheckedItem:
    item = Item(**{name: row[name] for name in Item.model_fields})
    coding = None
    if row["coding"]:
        saved = json.loads(row["coding"])
        candidates = [Candidate(**candidate) for candidate in saved["candidates"]]
        coding = Suggestion(candidates, next((c for c in candidates if c.code == saved["chosen"]), None))
    return CheckedItem(item, row["verdict"], row["origin"], row["original_name"], coding)


def dump_coding(coding: Suggestion | None) -> str | None:
    if coding is None:
        return None
    return json.dumps({"chosen": coding.chosen.code if coding.chosen else None,
                       "candidates": [asdict(candidate) for candidate in coding.candidates]})


def claim(path: Path) -> sqlite3.Connection:
    """Lock out other services for as long as the returned connection is open."""
    owner = sqlite3.connect(f"{path}.lock", timeout=0, isolation_level=None, check_same_thread=False)
    try:
        owner.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError as error:
        owner.close()
        raise StoreError(f"Database {path} is in use by another service. Stop it first.") from error
    return owner


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = Lock()  # threads share one connection, one at a time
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
        """Claim the right to run jobs, using a .lock file. Released on close or exit, including a crash."""
        self.owner = claim(self.path)

    def check(self) -> None:
        """Fails if the database cannot be read."""
        with self.lock:
            self.db.execute("SELECT 1 FROM users LIMIT 1").fetchone()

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
                raise StoreError(f"Database {path} was created by a newer version of this program.")
            for script in MIGRATIONS[version:]:
                for statement in script.split(";"):  # executescript would commit early
                    db.execute(statement)
            db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")

    def add(self, note: str, owner_id: int | None, model_id: str | None = None, own_key: bool = False) -> str:
        job_id = str(uuid4())
        with self._transaction() as db:
            db.execute("INSERT INTO extractions (id, note, owner_id, model_id, own_key, status, created_at) "
                       "VALUES (?, ?, ?, ?, ?, 'queued', ?)",
                       (job_id, note, owner_id, model_id, own_key, now()))
        return job_id

    def get(self, job_id: str) -> Job | None:
        with self._transaction() as db:
            # Items added by reviewers are not part of the model's result
            row = db.execute("SELECT e.*, u.name AS owner_name FROM extractions e "
                             "LEFT JOIN users u ON u.id = e.owner_id WHERE e.id = ?", (job_id,)).fetchone()
            items = db.execute("SELECT * FROM items WHERE extraction_id = ? AND origin != 'human' "
                               "ORDER BY id",
                               (job_id,)).fetchall()
        if row is None:
            return None
        result = None
        if row["status"] == "succeeded":
            result = ExtractionResult(
                items=[to_checked(i) for i in items if not i["dropped"]],
                dropped=[to_checked(i) for i in items if i["dropped"]],
                notices=json.loads(row["notices"]), calls=row["calls"],
                prompt_tokens=row["prompt_tokens"], completion_tokens=row["completion_tokens"],
                code_notice=row["code_notice"])
        return Job(id=row["id"], note=row["note"], status=row["status"],
                   created_at=datetime.fromisoformat(row["created_at"]), owner_id=row["owner_id"],
                   owner_name=row["owner_name"], started_at=when(row["started_at"]),
                   finished_at=when(row["finished_at"]), error=row["error"], model=row["model"],
                   prompts=json.loads(row["prompts"]) if row["prompts"] else None, result=result,
                   model_id=row["model_id"], own_key=bool(row["own_key"]))

    def queued(self) -> list[str]:
        """Ids of waiting jobs, oldest first."""
        with self._transaction() as db:
            rows = db.execute("SELECT id FROM extractions WHERE status = 'queued' ORDER BY seq").fetchall()
        return [row["id"] for row in rows]

    def notes_today(self, user_id: int) -> int:
        """Notes submitted today that a shared key pays for."""
        with self._transaction() as db:
            return db.execute("SELECT COUNT(*) FROM extractions WHERE owner_id = ? AND own_key = 0 "
                              "AND created_at >= ?", (user_id, today())).fetchone()[0]

    def start_question(self, user_id: int, own_key: bool, limit: int) -> int | None:
        """Record that a question is asked, but not its text. None if the user's daily limit is reached."""
        with self._transaction() as db:
            used = db.execute("SELECT COUNT(*) FROM questions WHERE user_id = ? AND own_key = 0 "
                              "AND created_at >= ?", (user_id, today())).fetchone()[0]
            if not own_key and used >= limit:
                return None
            return db.execute("INSERT INTO questions (user_id, own_key, created_at) VALUES (?, ?, ?)",
                              (user_id, own_key, now())).lastrowid

    def finish_question(self, question_id: int, model: str, prompt_tokens: int,
                        completion_tokens: int) -> None:
        with self._transaction() as db:
            db.execute("UPDATE questions SET model = ?, prompt_tokens = ?, completion_tokens = ? "
                       "WHERE id = ?",
                       (model, prompt_tokens, completion_tokens, question_id))

    def cancel_question(self, question_id: int) -> None:
        """The question never reached a model, so it does not count."""
        with self._transaction() as db:
            db.execute("DELETE FROM questions WHERE id = ?", (question_id,))

    def usage(self, days: int) -> list[Usage]:
        """Per user, most tokens first. Failed work counts, but without its tokens."""
        since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        with self._transaction() as db:
            rows = db.execute(
                "SELECT u.name, SUM(w.note) AS notes, SUM(1 - w.note) AS questions, "
                "SUM(COALESCE(w.sent, 0)) AS sent, SUM(COALESCE(w.received, 0)) AS received FROM ("
                "SELECT owner_id AS user_id, 1 AS note, prompt_tokens AS sent, completion_tokens AS received"
                ", created_at FROM extractions UNION ALL "
                "SELECT user_id, 0, prompt_tokens, completion_tokens, created_at FROM questions) w "
                "JOIN users u ON u.id = w.user_id WHERE w.created_at >= ? "
                "GROUP BY u.id ORDER BY sent + received DESC", (since,)).fetchall()
        return [Usage(*row) for row in rows]

    def start(self, job_id: str, model: str, prompts: dict[str, str]) -> None:
        with self._transaction() as db:
            db.execute("UPDATE extractions SET status = 'running', started_at = ?, model = ?, prompts = ? "
                       "WHERE id = ?", (now(), model, json.dumps(prompts), job_id))

    def succeed(self, job_id: str, result: ExtractionResult) -> None:
        """Write the result and status together, so a result is never half written."""
        rows = [(job_id, dropped, i.category, i.name, i.detail, i.status, i.evidence,
                 checked.verdict, checked.origin, checked.original_name, dump_coding(checked.coding))
                for dropped, group in ((False, result.items), (True, result.dropped))
                for checked in group for i in (checked.item,)]
        with self._transaction() as db:
            db.executemany("INSERT INTO items (extraction_id, dropped, category, name, detail, status, "
                           "evidence, verdict, origin, original_name, coding) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            db.execute("UPDATE extractions SET status = 'succeeded', finished_at = ?, notices = ?, "
                       "calls = ?, prompt_tokens = ?, completion_tokens = ?, code_notice = ? WHERE id = ?",
                       (now(), json.dumps(result.notices, ensure_ascii=False), result.calls,
                        result.prompt_tokens, result.completion_tokens, result.code_notice, job_id))

    def fail(self, job_id: str, error: str) -> None:
        with self._transaction() as db:
            db.execute("UPDATE extractions SET status = 'failed', finished_at = ?, error = ? WHERE id = ?",
                       (now(), error, job_id))

    def fail_unfinished(self, error: str) -> None:
        """Fail waiting and running jobs, after restoring a backup."""
        with self._transaction() as db:
            db.execute("UPDATE extractions SET status = 'failed', finished_at = ?, error = ? "
                       "WHERE status IN ('queued', 'running')", (now(), error))

    def fail_running(self, error: str) -> None:
        """Mark running jobs as failed. Only for startup, when they must be left over from an interruption."""
        with self._transaction() as db:
            db.execute("UPDATE extractions SET status = 'failed', finished_at = ?, error = ? "
                       "WHERE status = 'running'", (now(), error))

    def add_user(self, name: str, role: Role, key_hash: str) -> None:
        if not name.strip():
            raise StoreError("The name must not be empty")
        try:
            with self._transaction() as db:
                db.execute("INSERT INTO users (name, role, key_hash, created_at) VALUES (?, ?, ?, ?)",
                           (name, role, key_hash, now()))
        except sqlite3.IntegrityError as error:
            raise StoreError(f"{name} already exists. Use rotate to change the key") from error

    def set_key(self, name: str, key_hash: str) -> None:
        """Change the key and keep ownership; a disabled user is enabled again."""
        self._change_user(name, "UPDATE users SET key_hash = ?, disabled_at = NULL WHERE name = ?", key_hash)

    def disable_user(self, name: str) -> None:
        self._change_user(name, "UPDATE users SET disabled_at = ? WHERE name = ?", now())

    def _change_user(self, name: str, statement: str, value: str) -> None:
        with self._transaction() as db:
            if db.execute(statement, (value, name)).rowcount == 0:
                raise StoreError(f"No user named {name}")

    def users(self) -> list[User]:
        with self._transaction() as db:
            return [to_user(row) for row in db.execute("SELECT * FROM users ORDER BY id")]

    def find_user(self, key_hash: str) -> User | None:
        """Look up by key hash. Disabled users count as missing."""
        with self._transaction() as db:
            row = db.execute("SELECT * FROM users WHERE key_hash = ? AND disabled_at IS NULL",
                             (key_hash,)).fetchone()
        return to_user(row) if row else None

    def summaries(self, owner_id: int | None, unreviewed: bool, limit: int, offset: int) -> tuple[list, int]:
        """Newest first, plus the total. owner_id None means everyone's."""
        where = "WHERE (:owner IS NULL OR e.owner_id = :owner)"
        if unreviewed:
            where += f" AND e.status = 'succeeded' AND NOT {COMPLETE}"
        values = {"owner": owner_id, "limit": limit, "offset": offset}
        with self._transaction() as db:
            total = db.execute(f"SELECT COUNT(*) FROM extractions e {where}", values).fetchone()[0]
            rows = db.execute(
                f"SELECT e.id, e.status, e.created_at, substr(e.note, 1, 160) AS excerpt, "
                f"u.name AS owner_name, "
                f"({PENDING}) AS pending, {COMPLETE} AS complete "
                f"FROM extractions e LEFT JOIN users u ON u.id = e.owner_id {where} "
                f"ORDER BY e.seq DESC LIMIT :limit OFFSET :offset", values).fetchall()
            found = self._current_items(db, [r["id"] for r in rows])
        return [Summary(id=r["id"], status=r["status"], owner_name=r["owner_name"], excerpt=r["excerpt"],
                        created_at=datetime.fromisoformat(r["created_at"]), found=found[r["id"]],
                        pending=r["pending"], complete=bool(r["complete"])) for r in rows], total

    def library(self, owner_id: int | None) -> list[NoteItems]:
        """The current items of every finished note, newest first. owner_id None means everyone's."""
        with self._transaction() as db:
            rows = db.execute("SELECT id, substr(note, 1, 160) AS excerpt FROM extractions "
                              "WHERE status = 'succeeded' AND (:owner IS NULL OR owner_id = :owner) "
                              "ORDER BY seq DESC", {"owner": owner_id}).fetchall()
            found = self._current_items(db, [r["id"] for r in rows])
        return [NoteItems(r["id"], r["excerpt"], found[r["id"]]) for r in rows]

    @staticmethod
    def _current_items(db: sqlite3.Connection, ids: list[str]) -> dict[str, list[Item]]:
        """Items after any review, without dropped and removed ones."""
        found = {job_id: [] for job_id in ids}
        for i in db.execute("SELECT i.*, r.action, r.content FROM items i LEFT JOIN reviews r ON r.id = "
                            "(SELECT MAX(id) FROM reviews WHERE item_id = i.id) "
                            "WHERE i.extraction_id IN (SELECT value FROM json_each(?)) ORDER BY i.id",
                            (json.dumps(ids),)):
            kept = i["action"] in ("confirm", "edit", "add") or not i["dropped"]
            if kept and i["action"] != "remove":
                found[i["extraction_id"]].append(
                    Item.model_validate_json(i["content"]) if i["action"] == "edit" else to_checked(i).item)
        return found

    def review_state(self, job_id: str) -> tuple[list[StoredItem], list[Review]]:
        """Every item with its latest decision, and the full history, oldest first."""
        with self._transaction() as db:
            items = db.execute("SELECT * FROM items WHERE extraction_id = ? ORDER BY id",
                               (job_id,)).fetchall()
            rows = db.execute("SELECT r.*, u.name AS reviewer FROM reviews r "
                              "JOIN users u ON u.id = r.reviewer_id "
                              "WHERE r.extraction_id = ? ORDER BY r.id", (job_id,)).fetchall()
            codes = db.execute("SELECT c.*, u.name AS reviewer FROM code_reviews c "
                               "JOIN users u ON u.id = c.reviewer_id "
                               "WHERE c.extraction_id = ? ORDER BY c.id", (job_id,)).fetchall()
        history = [Review(r["item_id"], r["action"], r["reviewer"], datetime.fromisoformat(r["created_at"]),
                          Item.model_validate_json(r["content"]) if r["content"] else None) for r in rows]
        latest = {review.item_id: review for review in history}
        code_history = [Review(
            c["item_id"], "code", c["reviewer"], datetime.fromisoformat(c["created_at"]), name=c["name"],
            code=Candidate(**json.loads(c["code"])) if c["code"] else None) for c in codes]
        latest_code = {review.item_id: review for review in code_history}
        stored = [StoredItem(i["id"], to_checked(i), bool(i["dropped"]), latest.get(i["id"]),
                             latest_code.get(i["id"])) for i in items]
        order = [(r["id"], 0) for r in rows] + [(c["after_review"], 1) for c in codes]
        merged = sorted(zip(order, [*history, *code_history], strict=True), key=lambda pair: pair[0])
        return stored, [review for _, review in merged]

    def review_item(self, job_id: str, item_id: int, reviewer_id: int, action: Action,
                    content: Item | None = None) -> bool:
        """Record a decision. False if the item does not belong to this extraction."""
        with self._transaction() as db:
            if not db.execute("SELECT 1 FROM items WHERE id = ? AND extraction_id = ?",
                              (item_id, job_id)).fetchone():
                return False
            self._add_review(db, job_id, item_id, reviewer_id, action, content)
        return True

    def review_code(self, job_id: str, item_id: int, reviewer_id: int, name: str,
                    code: Candidate | None) -> None:
        """Record the code a reviewer wants for an item with this name, or that it should have none."""
        with self._transaction() as db:
            db.execute("INSERT INTO code_reviews (extraction_id, item_id, reviewer_id, name, code, "
                       "after_review, created_at) VALUES (?, ?, ?, ?, ?, "
                       "(SELECT COALESCE(MAX(id), 0) FROM reviews WHERE extraction_id = ?), ?)",
                       (job_id, item_id, reviewer_id, name, json.dumps(asdict(code)) if code else None,
                        job_id, now()))

    def add_item(self, job_id: str, reviewer_id: int, checked: CheckedItem) -> None:
        """Add an item the model missed."""
        i = checked.item
        with self._transaction() as db:
            cursor = db.execute("INSERT INTO items (extraction_id, dropped, category, name, detail, status, "
                                "evidence, verdict, origin) VALUES (?, 0, ?, ?, ?, ?, ?, ?, 'human')",
                                (job_id, i.category, i.name, i.detail, i.status, i.evidence, checked.verdict))
            self._add_review(db, job_id, cursor.lastrowid, reviewer_id, "add", i)

    def complete_review(self, job_id: str, reviewer_id: int) -> bool:
        """Sign off the whole extraction. False while items are still waiting for a decision."""
        with self._transaction() as db:
            if db.execute(f"SELECT ({PENDING}) FROM extractions e WHERE e.id = ?", (job_id,)).fetchone()[0]:
                return False
            self._add_review(db, job_id, None, reviewer_id, "complete", None)
        return True

    @staticmethod
    def _add_review(db: sqlite3.Connection, job_id: str, item_id: int | None, reviewer_id: int,
                    action: Action, content: Item | None) -> None:
        db.execute("INSERT INTO reviews (extraction_id, item_id, reviewer_id, action, content, created_at) "
                   "VALUES (?, ?, ?, ?, ?, ?)", (job_id, item_id, reviewer_id, action,
                                                 content.model_dump_json() if content else None, now()))
