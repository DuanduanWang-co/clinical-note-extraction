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
from app.services.auth import hash_key, new_key

URL = "/v1/extractions"
NOTE = "He took aspirin."
FOUND = json.dumps({"items": [
    {"category": "medication", "name": "aspirin", "status": "present", "evidence": "took aspirin"}]})


class BlockedProvider:
    """Does not return until released, to imitate a slow model."""
    model = "blocked"

    def __init__(self):
        self.started, self.release = Event(), Event()

    def complete(self, system: str, user: str) -> Completion:
        self.started.set()
        assert self.release.wait(5)
        return Completion(FOUND)


def body(note: str = NOTE) -> dict:
    return {"note": note}


def finish(client: TestClient, job_id: str) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = client.get(f"{URL}/{job_id}").json()
        if job["finished_at"]:
            return job
        time.sleep(0.01)
    raise AssertionError("The job did not finish within 5 seconds")


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "app.db")
    yield store
    store.close()


def login(store: Store, name: str = "alice", role: str = "user") -> dict:
    """Return headers with a key; rotates the key if the user exists."""
    key = new_key()
    if name in [user.name for user in store.users()]:
        store.set_key(name, hash_key(key))
    else:
        store.add_user(name, role, hash_key(key))
    return {"Authorization": f"Bearer {key}"}


def connect(provider, store: Store, **limits: int) -> TestClient:
    return TestClient(create_app(provider, store, **limits), headers=login(store))


def run(store: Store, *replies) -> dict:
    client = connect(FakeProvider(*replies), store)
    return finish(client, client.post(URL, json=body()).json()["id"])


def test_submit_then_read_result(store):
    client = connect(FakeProvider(FOUND), store)
    response = client.post(URL, json=body())
    job_id = response.json()["id"]
    assert response.status_code == 202 and response.headers["location"] == f"{URL}/{job_id}"

    job = finish(client, job_id)
    assert job["status"] == "succeeded" and job["error"] is None
    assert job["result"]["needs_review"] is False and job["result"]["calls"] == 1
    assert job["model"] == "fake"
    assert job["prompts"] == {"extract": "extraction_en_v4", "revise": "revise_en_v2"}
    item = job["result"]["items"][0]
    assert (item["name"], item["verdict"], item["origin"]) == ("aspirin", "verified", "extract")


def test_item_without_evidence_needs_review(store):
    bad = FOUND.replace("took aspirin", "was given aspirin")
    keep = json.dumps({"revisions": [{"id": 0, "action": "keep"}]})
    result = run(store, bad, keep)["result"]
    assert result["needs_review"] and result["items"][0]["needs_review"]


def test_current_prompt_is_used(store):
    provider = FakeProvider(FOUND)
    client = connect(provider, store)
    finish(client, client.post(URL, json=body()).json()["id"])
    assert provider.calls[0] == (load_prompt(CURRENT[0]), NOTE)


def test_slow_model_does_not_block_other_requests(store):
    provider = BlockedProvider()
    client = connect(provider, store)
    job_id = client.post(URL, json=body()).json()["id"]
    assert provider.started.wait(5)
    job = client.get(f"{URL}/{job_id}").json()
    assert job["status"] == "running" and job["result"] is None
    assert client.get("/health").json() == {"status": "ok"}
    provider.release.set()
    assert finish(client, job_id)["status"] == "succeeded"


def test_model_failure_is_reported(store):
    job = run(store, ProviderError("DeepSeek call failed"))
    assert (job["status"], job["error"], job["result"]) == ("failed", "DeepSeek call failed", None)


def test_unexpected_error_hides_note_and_worker_survives(capture, store):
    client = connect(FakeProvider(ValueError(NOTE), FOUND), store, workers=1)
    job = finish(client, client.post(URL, json=body()).json()["id"])
    assert (job["status"], job["error"]) == ("failed", "Internal error")
    assert "ValueError" in capture.getvalue() and NOTE not in capture.getvalue()
    assert finish(client, client.post(URL, json=body()).json()["id"])["status"] == "succeeded"


def test_full_queue_is_rejected(store):
    provider = BlockedProvider()
    client = connect(provider, store, workers=1, max_waiting=1)
    client.post(URL, json=body())
    assert provider.started.wait(5)  # the first is running, the second waits
    assert client.post(URL, json=body()).status_code == 202
    response = client.post(URL, json=body())
    assert response.status_code == 503 and response.headers["retry-after"] == "60"
    provider.release.set()


@pytest.mark.parametrize("payload", [
    body(note=" \n"),
    body(note="x" * (MAX_NOTE_LENGTH + 1)),
    {},
    {**body(), "unknown": 1},
])
def test_invalid_request_is_rejected_without_calling_model(payload, store):
    provider = FakeProvider()
    response = connect(provider, store).post(URL, json=payload)
    assert response.status_code == 422 and provider.calls == []


def test_validation_error_does_not_echo_note(store):
    client = connect(FakeProvider(), store)
    response = client.post(URL, json={"note": [NOTE]})
    assert response.status_code == 422 and NOTE not in response.text


def test_finished_result_survives_restart(tmp_path):
    first = Store(tmp_path / "app.db")
    before = run(first, FOUND)
    first.close()
    again = Store(tmp_path / "app.db")
    client = connect(FakeProvider(), again)
    assert client.get(f"{URL}/{before['id']}").json() == before
    again.close()


def test_restart_resumes_queued_but_not_interrupted(store):
    login(store)
    alice = store.users()[0].id
    interrupted, queued = store.add(NOTE, alice), store.add(NOTE, alice)
    store.start(interrupted, "fake", {})
    provider = FakeProvider(FOUND)
    client = connect(provider, store)
    assert finish(client, queued)["status"] == "succeeded"
    job = finish(client, interrupted)
    assert job["status"] == "failed" and "submit it again" in job["error"]
    assert len(provider.calls) == 1  # the interrupted job did not call the model again


def test_worker_survives_database_error(store, monkeypatch, caplog):
    client = connect(FakeProvider(FOUND, FOUND), store, workers=1)

    def broken(*args):
        raise OSError(NOTE)

    with monkeypatch.context() as patch:
        patch.setattr(store, "succeed", broken)
        assert finish(client, client.post(URL, json=body()).json()["id"])["error"] == "Internal error"
    assert NOTE not in caplog.text
    assert finish(client, client.post(URL, json=body()).json()["id"])["status"] == "succeeded"


def test_unencodable_note_is_rejected(store):
    raw = '{"note": "bad \\ud800"}'
    response = connect(FakeProvider(), store).post(
        URL, content=raw, headers={"Content-Type": "application/json"})
    assert response.status_code == 422


def test_unknown_id_is_not_found(store):
    assert connect(FakeProvider(), store).get(f"{URL}/nope").status_code == 404


@pytest.mark.parametrize("headers", [
    {}, {"Authorization": "Bearer wrong"}, {"Authorization": "Bearer "}, {"Authorization": "Basic YTpi"},
])
def test_valid_key_is_required(store, headers):
    provider = FakeProvider(FOUND)
    client = TestClient(create_app(provider, store), headers=headers)
    job_id = store.add(NOTE, None)
    for response in (client.post(URL, json=body()), client.get(f"{URL}/{job_id}"), client.get(f"{URL}/nope")):
        assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"
    assert store.queued() == [job_id] and provider.calls == []
    assert client.get("/health").status_code == 200


def test_every_route_except_health_requires_key(store):
    """Fails if a new route is added without authentication."""
    paths = TestClient(create_app(FakeProvider(), store)).get("/openapi.json").json()["paths"]
    open_paths = [path for path, methods in paths.items()
                  for route in methods.values() if not route.get("security")]
    assert open_paths == ["/health"]


def test_user_sees_only_own_results_and_reviewer_sees_all(store):
    client = connect(FakeProvider(FOUND), store)
    job_id = client.post(URL, json=body()).json()["id"]
    assert finish(client, job_id)["submitted_by"] == "alice"

    other = client.get(f"{URL}/{job_id}", headers=login(store, "bob"))
    missing = client.get(f"{URL}/nope", headers=login(store, "bob"))
    assert other.status_code == missing.status_code == 404 and other.json() == missing.json()

    seen = client.get(f"{URL}/{job_id}", headers=login(store, "carol", "reviewer"))
    assert seen.status_code == 200 and seen.json()["submitted_by"] == "alice"


def test_result_without_owner_is_only_for_reviewer(store):
    client = connect(FakeProvider(), store)
    job_id = store.add(NOTE, None)
    assert client.get(f"{URL}/{job_id}").status_code == 404
    assert client.get(f"{URL}/{job_id}", headers=login(store, "carol", "reviewer")).status_code == 200


def test_disable_and_rotate_take_effect_immediately(store):
    client = connect(FakeProvider(FOUND), store)
    job_id = client.post(URL, json=body()).json()["id"]
    finish(client, job_id)
    store.disable_user("alice")
    assert client.get(f"{URL}/{job_id}").status_code == 401
    renewed = login(store)
    assert client.get(f"{URL}/{job_id}").status_code == 401  # the old key still fails
    assert client.get(f"{URL}/{job_id}", headers=renewed).status_code == 200  # ownership is unchanged
