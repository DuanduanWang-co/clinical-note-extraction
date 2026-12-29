"""Logs, metrics, health, daily limits and backups."""
import json
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from test_api import FOUND, NOTE, URL, connect, finish, login

from app.api.main import create_app
from app.providers.fake import FakeProvider
from app.repositories import store as store_module
from app.repositories.backup import backup, restore
from app.repositories.store import Store, StoreError

QUESTION = "Which secret drug did he take?"
ANSWER = json.dumps({"answerable": True, "answer": "Aspirin.", "quotes": ["took aspirin"]})
KEY = "sk-users-own-key"


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "app.db")
    yield store
    store.close()


def ask(client, job_id, **headers):
    return client.post(f"{URL}/{job_id}/questions", json={"question": QUESTION}, headers=headers)


def test_logs_describe_work_without_its_content(capture, store):
    client = connect(FakeProvider(FOUND, ANSWER), store)
    job_id = client.post(URL, json={"note": NOTE}, headers={"X-Model-Key": KEY}).json()["id"]
    finish(client, job_id)
    response = ask(client, job_id)
    assert response.json()["outcome"] == "answered"
    client.get(f"/{QUESTION}")
    text = capture.getvalue()
    events = [json.loads(line) for line in text.splitlines()]
    asked = next(e for e in events if e.get("request") == response.headers["x-request-id"])
    assert (asked["route"], asked["status"], asked["user"]) == (f"{URL}/{{job_id}}/questions", 200, 1)
    job = next(e for e in events if e["event"] == "job")
    assert (job["job"], job["status"], job["calls"]) == (job_id, "succeeded", 1)
    access_key = client.headers["authorization"].split()[1]
    assert not any(secret in text for secret in ("aspirin", "secret", "Aspirin", KEY, access_key))


def test_crash_in_a_request_hides_its_text(capture, store, monkeypatch):
    client = connect(FakeProvider(), store)

    def crash(*_):
        raise ValueError(NOTE)

    monkeypatch.setattr(store, "summaries", crash)
    response = client.get(URL)
    assert response.status_code == 500 and response.headers["x-request-id"] in response.json()["detail"]
    assert "ValueError" in capture.getvalue() and NOTE not in capture.getvalue() + response.text


def test_health_notices_a_broken_database(capture, store):
    client = connect(FakeProvider(), store)
    assert client.get("/health").json() == {"status": "ok"}
    assert "app_healthy 1.0" in client.get("/metrics").text
    store.db.close()
    assert client.get("/health").status_code == 503
    assert "app_healthy 0.0" in client.get("/metrics").text


def test_metrics_count_work(store):
    client = connect(FakeProvider(FOUND), store)

    def value(name):
        lines = client.get("/metrics").text.splitlines()
        return float(next(line for line in lines if line.startswith(name + " ")).split()[-1])

    series = 'app_jobs_total{model="only",status="succeeded"}'
    before = value(series)
    finish(client, client.post(URL, json={"note": NOTE}).json()["id"])
    assert value(series) == before + 1 and value("app_jobs_waiting") == 0


def test_daily_limits_apply_per_user_and_reset(store, monkeypatch):
    app = create_app(FakeProvider(*[FOUND] * 3, *[ANSWER] * 3), store, daily_notes=1, daily_questions=1)
    alice, bob = (TestClient(app, headers=login(store, name)) for name in ("alice", "bob"))
    job_id = alice.post(URL, json={"note": NOTE}).json()["id"]
    finish(alice, job_id)
    refused = alice.post(URL, json={"note": NOTE})
    assert refused.status_code == 429 and 0 < int(refused.headers["retry-after"]) <= 86400
    finish(alice, job_id)
    assert finish(bob, bob.post(URL, json={"note": NOTE}).json()["id"])["status"] == "succeeded"
    assert [ask(alice, job_id).status_code for _ in range(2)] == [200, 429]
    monkeypatch.setattr(store_module, "today", lambda: "9999")
    assert ask(alice, job_id).status_code == 200


def test_own_keys_have_no_limit_and_are_not_counted(store):
    user = login(store) and store.users()[0].id
    assert store.start_question(user, True, limit=0) and store.start_question(user, False, limit=0) is None
    store.add(NOTE, user, own_key=True)
    assert store.notes_today(user) == 0


def test_cancelled_question_is_not_counted(store):
    user = login(store) and store.users()[0].id
    store.cancel_question(store.start_question(user, False, limit=1))
    assert store.start_question(user, False, limit=1)


def test_usage_adds_notes_and_questions(store):
    client = connect(FakeProvider(FOUND, ANSWER), store)
    job_id = client.post(URL, json={"note": NOTE}).json()["id"]
    done = finish(client, job_id)
    ask(client, job_id)
    usage, = store.usage(days=1)
    assert (usage.name, usage.notes, usage.questions) == ("alice", 1, 1)
    assert usage.prompt_tokens >= done["result"]["prompt_tokens"]


def test_backup_while_running_then_restore(store, tmp_path):
    store.claim()
    login(store)
    waiting = store.add(NOTE, 1)
    copy = backup(store.path, tmp_path / "backups", keep=2)
    later = store.add(NOTE, 1)
    with pytest.raises(StoreError, match="in use"):
        restore(copy, store.path)
    assert store.get(later)
    store.close()

    previous = restore(copy, store.path)
    with closing(Store(store.path)) as restored, closing(Store(previous)) as old:
        assert restored.get(later) is None and old.get(later)
        assert "submit it again" in restored.get(waiting).error and restored.queued() == []


def test_leftover_journal_is_not_applied_to_the_restored_database(store, tmp_path):
    copy = backup(store.path, tmp_path / "backups", keep=2)
    store.close()
    journal = store.path.with_name("app.db-journal")
    journal.write_bytes(b"old")
    previous = restore(copy, store.path)
    assert not journal.exists() and previous.with_name(f"{previous.name}-journal").read_bytes() == b"old"


def test_only_the_newest_backups_are_kept(store, tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    (folder / "mine.db").touch()
    made = [backup(store.path, folder, keep=2) for _ in range(3)]
    assert sorted(folder.iterdir()) == sorted([*made[1:], folder / "mine.db"])


@pytest.mark.parametrize("content", ["text", "empty", "newer"])
def test_unusable_backups_are_refused_and_nothing_changes(store, tmp_path, content):
    login(store)
    store.close()
    bad = tmp_path / "bad.db"
    if content == "text":
        bad.write_bytes(b"not a database" * 100)
    else:
        with closing(sqlite3.connect(bad)) as db:
            db.execute(f"PRAGMA user_version = {999 if content == 'newer' else 0}")
    before = store.path.read_bytes()
    with pytest.raises(StoreError):
        restore(bad, store.path)
    assert store.path.read_bytes() == before
