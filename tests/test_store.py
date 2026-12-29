import sqlite3

import pytest

import app.repositories.store as module
from app.repositories.store import Store, StoreError
from app.schema import Item
from app.workflows.extraction import CheckedItem, ExtractionResult

NOTE = "Allergies: penicillin allergy.\r\n trailing space "


def checked(name: str, **changes) -> CheckedItem:
    item = Item(category="allergy", name=name, detail="rash", status="history", evidence=f"{name} allergy")
    return CheckedItem(item, **{"verdict": "verified", **changes})


RESULT = ExtractionResult(
    items=[checked("penicillin", original_name="penicillins"),
           checked("cephalosporin", verdict="review", origin="recall")],
    dropped=[checked("sulfa", verdict="not_found")],
    notices=["Revision not completed"], calls=3, prompt_tokens=10, completion_tokens=20,
)


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "app.db")
    yield store
    store.close()


def test_everything_is_read_back_unchanged(store):
    job_id = store.add(NOTE, None)
    assert store.get(job_id).status == "queued"
    store.start(job_id, "fake", {"extract": "v1"})
    assert store.get(job_id).status == "running" and store.get(job_id).result is None
    store.succeed(job_id, RESULT)
    job = store.get(job_id)
    assert (job.note, job.status) == (NOTE, "succeeded")
    assert (job.model, job.prompts, job.result) == ("fake", {"extract": "v1"}, RESULT)
    assert job.created_at <= job.started_at <= job.finished_at


def test_results_are_not_mixed_up(store):
    first, second = store.add(NOTE, None), store.add(NOTE, None)
    store.succeed(first, RESULT)
    store.succeed(second, ExtractionResult([], 0, 0))
    assert store.get(first).result == RESULT and store.get(second).result.items == []


def test_queued_keeps_submission_order(store):
    ids = [store.add(NOTE, None) for _ in range(5)]
    store.fail(ids[2], "x")
    assert store.queued() == ids[:2] + ids[3:]


def test_failed_write_leaves_nothing_behind(store):
    job_id = store.add(NOTE, None)
    broken = ExtractionResult([checked("penicillin"), checked("cephalosporin", verdict=None)], 0, 0)
    with pytest.raises(sqlite3.IntegrityError):
        store.succeed(job_id, broken)
    assert store.get(job_id).status == "queued"
    store.succeed(job_id, RESULT)
    assert store.get(job_id).result == RESULT


def test_only_one_service_can_run_jobs(store, tmp_path):
    store.claim()
    other = Store(tmp_path / "app.db")  # management commands can open it too
    with pytest.raises(StoreError, match="in use by another service"):
        other.claim()
    store.close()
    other.claim()  # released on close
    other.close()


def test_first_version_database_is_upgraded(tmp_path, monkeypatch):
    path = tmp_path / "app.db"
    with monkeypatch.context() as patch:
        patch.setattr(module, "MIGRATIONS", module.MIGRATIONS[:1])
        Store(path).close()
    db = sqlite3.connect(path)
    db.execute("INSERT INTO extractions (id, note, language, status, created_at) "
               "VALUES ('old', ?, 'en', 'queued', '2026-12-27T00:00:00+00:00')", (NOTE,))
    db.commit()
    db.close()
    upgraded = Store(path)
    job = upgraded.get("old")
    assert (job.note, job.owner_id, job.owner_name) == (NOTE, None, None)
    upgraded.close()


def test_upgrade_keeps_existing_data(tmp_path, monkeypatch):
    path = tmp_path / "app.db"
    old = Store(path)
    job_id = old.add(NOTE, None)
    old.close()
    monkeypatch.setattr(module, "MIGRATIONS", [*module.MIGRATIONS, "ALTER TABLE items ADD COLUMN extra TEXT"])
    upgraded = Store(path)
    assert upgraded.get(job_id).note == NOTE
    upgraded.close()
    monkeypatch.undo()
    with pytest.raises(StoreError, match="newer version"):
        Store(path)


def test_failed_upgrade_is_rolled_back(tmp_path, monkeypatch):
    path = tmp_path / "app.db"
    Store(path).close()
    monkeypatch.setattr(module, "MIGRATIONS", [*module.MIGRATIONS, "CREATE TABLE extra (id); BROKEN"])
    with pytest.raises(sqlite3.OperationalError):
        Store(path)
    monkeypatch.undo()
    Store(path).close()  # still the old version, opens normally


def test_note_is_not_shown_in_repr(store):
    assert "penicillin" not in repr(store.get(store.add(NOTE, None)))
