import sqlite3

import pytest

import app.repositories.store as module
from app.repositories.store import Store, StoreError
from app.schema import Item
from app.workflows.extraction import CheckedItem, ExtractionResult

NOTE = "过敏史：青霉素过敏。\r\n 末尾空格 "


def checked(name: str, **changes) -> CheckedItem:
    item = Item(category="allergy", name=name, detail="皮疹", status="history", evidence=f"{name}过敏")
    return CheckedItem(item, **{"verdict": "verified", **changes})


RESULT = ExtractionResult(
    items=[checked("青霉素", original_name="青霉素类"), checked("头孢", verdict="review", origin="recall")],
    dropped=[checked("磺胺", verdict="not_found")],
    notices=["修正未完成"], calls=3, prompt_tokens=10, completion_tokens=20,
)


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "app.db")
    yield store
    store.close()


def test_everything_is_read_back_unchanged(store):
    job_id = store.add(NOTE, "zh")
    assert store.get(job_id).status == "queued"
    store.start(job_id, "fake", {"extract": "v1"})
    assert store.get(job_id).status == "running" and store.get(job_id).result is None
    store.succeed(job_id, RESULT)
    job = store.get(job_id)
    assert (job.note, job.language, job.status) == (NOTE, "zh", "succeeded")
    assert (job.model, job.prompts, job.result) == ("fake", {"extract": "v1"}, RESULT)
    assert job.created_at <= job.started_at <= job.finished_at


def test_results_are_not_mixed_up(store):
    first, second = store.add(NOTE, "zh"), store.add(NOTE, "zh")
    store.succeed(first, RESULT)
    store.succeed(second, ExtractionResult([], 0, 0))
    assert store.get(first).result == RESULT and store.get(second).result.items == []


def test_queued_keeps_submission_order(store):
    ids = [store.add(NOTE, "zh") for _ in range(5)]
    store.fail(ids[2], "x")
    assert store.queued() == ids[:2] + ids[3:]


def test_failed_write_leaves_nothing_behind(store):
    job_id = store.add(NOTE, "zh")
    broken = ExtractionResult([checked("青霉素"), checked("头孢", verdict=None)], 0, 0)
    with pytest.raises(sqlite3.IntegrityError):
        store.succeed(job_id, broken)
    assert store.get(job_id).status == "queued"
    store.succeed(job_id, RESULT)
    assert store.get(job_id).result == RESULT


def test_second_program_cannot_open_database(store, tmp_path):
    with pytest.raises(StoreError, match="正被另一个程序使用"):
        Store(tmp_path / "app.db")
    assert store.get(store.add(NOTE, "zh"))  # 先打开的不受影响


def test_upgrade_keeps_existing_data(tmp_path, monkeypatch):
    path = tmp_path / "app.db"
    old = Store(path)
    job_id = old.add(NOTE, "zh")
    old.close()
    monkeypatch.setattr(module, "MIGRATIONS", [*module.MIGRATIONS, "ALTER TABLE items ADD COLUMN extra TEXT"])
    upgraded = Store(path)
    assert upgraded.get(job_id).note == NOTE
    upgraded.close()
    monkeypatch.undo()
    with pytest.raises(StoreError, match="更新版本"):
        Store(path)


def test_failed_upgrade_is_rolled_back(tmp_path, monkeypatch):
    path = tmp_path / "app.db"
    Store(path).close()
    monkeypatch.setattr(module, "MIGRATIONS", [*module.MIGRATIONS, "CREATE TABLE extra (id); BROKEN"])
    with pytest.raises(sqlite3.OperationalError):
        Store(path)
    monkeypatch.undo()
    Store(path).close()  # 仍是旧版本，可以正常打开


def test_note_is_not_shown_in_repr(store):
    assert "青霉素" not in repr(store.get(store.add(NOTE, "zh")))
