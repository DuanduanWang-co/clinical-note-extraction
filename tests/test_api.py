import json
import time
from threading import Event

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.api.models import MAX_NOTE_LENGTH
from app.core.prompts import CURRENT, load_prompt
from app.providers.base import Completion, ProviderError
from app.providers.fake import FakeProvider
from app.repositories.store import Store

URL = "/v1/extractions"
NOTE = "He took aspirin."
FOUND = json.dumps({"items": [
    {"category": "medication", "name": "aspirin", "status": "present", "evidence": "took aspirin"}]})


class BlockedProvider:
    """收到放行信号之前一直不返回，用来模拟很慢的模型。"""
    model = "blocked"

    def __init__(self):
        self.started, self.release = Event(), Event()

    def complete(self, system: str, user: str) -> Completion:
        self.started.set()
        assert self.release.wait(5)
        return Completion(FOUND)


def body(note: str = NOTE, language: str = "en") -> dict:
    return {"note": note, "language": language}


def finish(client: TestClient, job_id: str) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = client.get(f"{URL}/{job_id}").json()
        if job["finished_at"]:
            return job
        time.sleep(0.01)
    raise AssertionError("任务没有在 5 秒内完成")


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "app.db")
    yield store
    store.close()


def run(store: Store, *replies) -> dict:
    client = TestClient(create_app(FakeProvider(*replies), store))
    return finish(client, client.post(URL, json=body()).json()["id"])


def test_submit_then_read_result(store):
    client = TestClient(create_app(FakeProvider(FOUND), store))
    response = client.post(URL, json=body())
    job_id = response.json()["id"]
    assert response.status_code == 202 and response.headers["location"] == f"{URL}/{job_id}"

    job = finish(client, job_id)
    assert job["status"] == "succeeded" and job["error"] is None
    assert job["result"]["needs_review"] is False and job["result"]["calls"] == 1
    assert job["model"] == "fake"
    assert job["prompts"] == {"extract": "extraction_en_v2", "revise": "revise_en_v2"}
    item = job["result"]["items"][0]
    assert (item["name"], item["verdict"], item["origin"]) == ("aspirin", "verified", "extract")


def test_item_without_evidence_needs_review(store):
    bad = FOUND.replace("took aspirin", "was given aspirin")
    keep = json.dumps({"revisions": [{"id": 0, "action": "keep"}]})
    result = run(store, bad, keep)["result"]
    assert result["needs_review"] and result["items"][0]["needs_review"]


@pytest.mark.parametrize("language", CURRENT)
def test_language_selects_prompt(language, store):
    provider = FakeProvider(FOUND)
    client = TestClient(create_app(provider, store))
    finish(client, client.post(URL, json=body(language=language)).json()["id"])
    assert provider.calls[0] == (load_prompt(CURRENT[language][0]), NOTE)


def test_slow_model_does_not_block_other_requests(store):
    provider = BlockedProvider()
    client = TestClient(create_app(provider, store))
    job_id = client.post(URL, json=body()).json()["id"]
    assert provider.started.wait(5)
    job = client.get(f"{URL}/{job_id}").json()
    assert job["status"] == "running" and job["result"] is None
    assert client.get("/health").json() == {"status": "ok"}
    provider.release.set()
    assert finish(client, job_id)["status"] == "succeeded"


def test_model_failure_is_reported(store):
    job = run(store, ProviderError("调用 DeepSeek 失败"))
    assert (job["status"], job["error"], job["result"]) == ("failed", "调用 DeepSeek 失败", None)


def test_unexpected_error_hides_note_and_worker_survives(caplog, store):
    client = TestClient(create_app(FakeProvider(ValueError(NOTE), FOUND), store, workers=1))
    job = finish(client, client.post(URL, json=body()).json()["id"])
    assert (job["status"], job["error"]) == ("failed", "内部错误")
    assert "ValueError" in caplog.text and NOTE not in caplog.text
    assert finish(client, client.post(URL, json=body()).json()["id"])["status"] == "succeeded"


def test_full_queue_is_rejected(store):
    provider = BlockedProvider()
    client = TestClient(create_app(provider, store, workers=1, max_waiting=1))
    client.post(URL, json=body())
    assert provider.started.wait(5)  # 第一个在执行，第二个在排队
    assert client.post(URL, json=body()).status_code == 202
    response = client.post(URL, json=body())
    assert response.status_code == 503 and response.headers["retry-after"] == "60"
    provider.release.set()


@pytest.mark.parametrize("payload", [
    body(note=" \n"),
    body(note="x" * (MAX_NOTE_LENGTH + 1)),
    body(language="fr"),
    {"note": NOTE},
    {**body(), "unknown": 1},
])
def test_invalid_request_is_rejected_without_calling_model(payload, store):
    provider = FakeProvider()
    response = TestClient(create_app(provider, store)).post(URL, json=payload)
    assert response.status_code == 422 and provider.calls == []


def test_validation_error_does_not_echo_note(store):
    client = TestClient(create_app(FakeProvider(), store))
    response = client.post(URL, json={"note": [NOTE], "language": "en"})
    assert response.status_code == 422 and NOTE not in response.text


def test_finished_result_survives_restart(tmp_path):
    first = Store(tmp_path / "app.db")
    before = run(first, FOUND)
    first.close()
    again = Store(tmp_path / "app.db")
    client = TestClient(create_app(FakeProvider(), again))
    assert client.get(f"{URL}/{before['id']}").json() == before
    again.close()


def test_restart_resumes_queued_but_not_interrupted(store):
    interrupted, queued = store.add(NOTE, "en"), store.add(NOTE, "en")
    store.start(interrupted, "fake", {})
    provider = FakeProvider(FOUND)
    client = TestClient(create_app(provider, store))
    assert finish(client, queued)["status"] == "succeeded"
    job = finish(client, interrupted)
    assert job["status"] == "failed" and "重新提交" in job["error"]
    assert len(provider.calls) == 1  # 中断的任务没有再次调用模型


def test_worker_survives_database_error(store, monkeypatch, caplog):
    client = TestClient(create_app(FakeProvider(FOUND, FOUND), store, workers=1))

    def broken(*args):
        raise OSError(NOTE)

    with monkeypatch.context() as patch:
        patch.setattr(store, "succeed", broken)
        assert finish(client, client.post(URL, json=body()).json()["id"])["error"] == "内部错误"
    assert NOTE not in caplog.text
    assert finish(client, client.post(URL, json=body()).json()["id"])["status"] == "succeeded"


def test_unencodable_note_is_rejected(store):
    raw = '{"note": "bad \\ud800", "language": "en"}'
    response = TestClient(create_app(FakeProvider(), store)).post(
        URL, content=raw, headers={"Content-Type": "application/json"})
    assert response.status_code == 422


def test_unknown_id_is_not_found(store):
    assert TestClient(create_app(FakeProvider(), store)).get(f"{URL}/nope").status_code == 404
