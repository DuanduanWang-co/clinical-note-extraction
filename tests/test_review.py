"""Reviewing through the API, with a fake model."""
import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.providers.fake import FakeProvider
from app.repositories.store import Store
from app.schema import Item
from app.services.auth import hash_key, new_key
from app.workflows.extraction import CheckedItem, ExtractionResult

URL = "/v1/extractions"
NOTE = "He took aspirin for chest pain. Pupils were dilated. No fever."
NEW = {"category": "abnormal_finding", "name": "fever", "detail": "", "status": "negated",
       "evidence": "No fever"}


def checked(name, evidence, verdict="verified", origin="extract", category="abnormal_finding") -> CheckedItem:
    item = Item(category=category, name=name, status="present", evidence=evidence)
    return CheckedItem(item, verdict, origin)


RESULT = ExtractionResult(
    items=[checked("aspirin", "took aspirin", category="medication"),
           checked("dilated pupils", "Pupils were dilated", "review")],
    dropped=[checked("cough", "had a cough", "not_found")], prompt_tokens=1, completion_tokens=1)


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "app.db")
    yield store
    store.close()


@pytest.fixture
def clients(store):
    app = create_app(FakeProvider(), store)
    result = {}
    for name, role in (("alice", "user"), ("bob", "user"), ("rita", "reviewer"), ("sam", "reviewer")):
        key = new_key()
        store.add_user(name, role, hash_key(key))
        result[name] = TestClient(app, headers={"Authorization": f"Bearer {key}"})
    return result


@pytest.fixture
def job_id(store, clients):
    alice = next(u.id for u in store.users() if u.name == "alice")
    job_id = store.add(NOTE, alice)
    store.succeed(job_id, RESULT)
    return job_id


def decide(client, job_id, item, action, content=None):
    body = {"action": action} | ({"item": content} if content else {})
    return client.post(f"{URL}/{job_id}/items/{item['id']}/review", json=body)


def test_detail_shows_note_states_and_spans(clients, job_id):
    job = clients["alice"].get(f"{URL}/{job_id}").json()
    result = job["result"]
    assert job["note"] == NOTE and (result["pending"], result["review_complete"]) == (1, False)
    assert [i["state"] for i in result["items"] + result["dropped"]] == ["auto", "pending", "dropped"]
    start, end = result["items"][0]["spans"][0]
    assert NOTE[start:end] == "took aspirin" and result["dropped"][0]["spans"] == []


def test_edit_keeps_the_original_and_can_be_undone(clients, job_id, store):
    rita = clients["rita"]
    item = rita.get(f"{URL}/{job_id}").json()["result"]["items"][1]
    content = {**NEW, "name": "pupils dilated", "status": "present", "evidence": "pupils were dilated"}
    result = decide(rita, job_id, item, "edit", content).json()["result"]
    edited = result["items"][1]
    assert (edited["name"], edited["current"]["name"], edited["state"]) == (
        "dilated pupils", "pupils dilated", "edited")
    assert edited["reviewed_by"] == "rita" and result["pending"] == 0
    assert store.get(job_id).result == RESULT  # the model's result is untouched

    result = decide(clients["sam"], job_id, item, "reset").json()["result"]
    assert result["items"][1]["state"] == "pending" and result["pending"] == 1
    assert [(h["action"], h["reviewer"]) for h in result["history"]] == [("edit", "rita"), ("reset", "sam")]
    assert result["history"][0]["content"]["name"] == "pupils dilated"


def test_automatic_and_dropped_items_can_be_changed(clients, job_id):
    rita = clients["rita"]
    result = rita.get(f"{URL}/{job_id}").json()["result"]
    removed = decide(rita, job_id, result["items"][0], "remove").json()["result"]["items"][0]
    assert removed["state"] == "removed"
    restored = decide(rita, job_id, result["dropped"][0], "confirm").json()["result"]["dropped"][0]
    assert restored["state"] == "confirmed"


def test_added_item_is_separate_from_the_model_result(clients, job_id, store):
    response = clients["rita"].post(f"{URL}/{job_id}/items", json=NEW)
    added = response.json()["result"]["items"][-1]
    assert response.status_code == 201
    assert (added["name"], added["origin"], added["state"], added["reviewed_by"]) == (
        "fever", "human", "added", "rita")
    assert store.get(job_id).result == RESULT


def test_review_is_completed_only_when_nothing_is_waiting(clients, job_id):
    rita = clients["rita"]
    items = rita.get(f"{URL}/{job_id}").json()["result"]["items"]
    assert rita.post(f"{URL}/{job_id}/complete").status_code == 409
    decide(rita, job_id, items[1], "confirm")
    assert rita.post(f"{URL}/{job_id}/complete").json()["result"]["review_complete"]
    assert rita.get(URL, params={"unreviewed": True}).json()["total"] == 0
    reopened = decide(rita, job_id, items[0], "remove").json()["result"]
    assert not reopened["review_complete"]


@pytest.mark.parametrize("change", [
    {"evidence": "had a stroke"}, {"evidence": " "}, {"name": ""}, {"status": "maybe"}, {"extra": 1},
])
def test_bad_content_is_rejected(clients, job_id, change):
    rita = clients["rita"]
    item = rita.get(f"{URL}/{job_id}").json()["result"]["items"][0]
    assert rita.post(f"{URL}/{job_id}/items", json=NEW | change).status_code == 422
    assert decide(rita, job_id, item, "edit", NEW | change).status_code == 422
    assert rita.get(f"{URL}/{job_id}").json()["result"]["history"] == []


def test_edit_needs_content_and_others_do_not(clients, job_id):
    rita = clients["rita"]
    item = rita.get(f"{URL}/{job_id}").json()["result"]["items"][0]
    assert decide(rita, job_id, item, "edit").status_code == 422
    assert decide(rita, job_id, item, "remove", NEW).status_code == 422
    assert decide(rita, job_id, item, "complete").status_code == 422


def test_only_reviewers_can_review(clients, job_id):
    item = clients["alice"].get(f"{URL}/{job_id}").json()["result"]["items"][0]
    for name, status in (("alice", 403), ("bob", 404)):
        client = clients[name]
        assert decide(client, job_id, item, "remove").status_code == status
        assert client.post(f"{URL}/{job_id}/items", json=NEW).status_code == status
        assert client.post(f"{URL}/{job_id}/complete").status_code == status


def test_item_must_belong_to_the_extraction(clients, job_id, store):
    other = store.add(NOTE, None)
    store.succeed(other, RESULT)
    item = clients["rita"].get(f"{URL}/{other}").json()["result"]["items"][0]
    assert decide(clients["rita"], job_id, item, "remove").status_code == 404
    assert decide(clients["rita"], job_id, {"id": 10**30}, "remove").status_code == 422


def test_unfinished_extraction_cannot_be_reviewed(clients, store):
    job_id = store.add(NOTE, None)
    store.fail(job_id, "x")
    assert clients["rita"].post(f"{URL}/{job_id}/complete").status_code == 409


def test_list_is_filtered_by_role_and_paged(clients, job_id, store):
    newer = store.add("Second note", None)
    everything = clients["rita"].get(URL).json()
    assert [e["id"] for e in everything["extractions"]] == [newer, job_id] and everything["total"] == 2
    own = clients["alice"].get(URL).json()
    assert [e["id"] for e in own["extractions"]] == [job_id]
    assert (own["extractions"][0]["items"], own["extractions"][0]["pending"]) == (2, 1)
    assert clients["bob"].get(URL).json() == {"total": 0, "extractions": []}
    page = clients["rita"].get(URL, params={"limit": 1, "offset": 1}).json()
    assert [e["id"] for e in page["extractions"]] == [job_id] and page["total"] == 2
    unreviewed = clients["rita"].get(URL, params={"unreviewed": True}).json()
    assert [e["id"] for e in unreviewed["extractions"]] == [job_id]


def test_me_and_pages(clients):
    assert clients["rita"].get("/v1/me").json() == {"name": "rita", "role": "reviewer", "codes": None}
    page = clients["rita"].get("/")
    assert page.status_code == 200 and "default-src 'self'" in page.headers["content-security-policy"]
    assert clients["rita"].get("/v1/me").headers["cache-control"] == "no-store"
    assert "content-security-policy" not in clients["rita"].get("/docs").headers


def test_mentions_mark_the_name_only_inside_its_evidence(store, clients):
    note = "Fever yesterday. Today he has fever."
    alice = next(u.id for u in store.users() if u.name == "alice")
    job_id = store.add(note, alice)
    store.succeed(job_id, ExtractionResult(
        items=[checked("fever", "has fever"), checked("high temperature", "has fever", "review")],
        prompt_tokens=1, completion_tokens=1))
    named, unnamed = clients["alice"].get(f"{URL}/{job_id}").json()["result"]["items"]
    assert named["mentions"] == [[30, 35]] and unnamed["mentions"] == []


def test_list_shows_what_was_extracted_after_review(clients, job_id):
    rita = clients["rita"]
    result = rita.get(f"{URL}/{job_id}").json()["result"]
    aspirin, pupils = result["items"]

    def found():
        summary = rita.get(URL).json()["extractions"][0]
        assert summary["items"] == len(summary["found"])
        return [(i["category"], i["name"], i["status"]) for i in summary["found"]]

    assert [name for _, name, _ in found()] == ["aspirin", "dilated pupils"]
    decide(rita, job_id, aspirin, "remove")
    decide(rita, job_id, pupils, "edit", {**NEW, "name": "no fever"})
    decide(rita, job_id, result["dropped"][0], "confirm")
    assert found() == [("abnormal_finding", "no fever", "negated"), ("abnormal_finding", "cough", "present")]
    decide(rita, job_id, aspirin, "reset")
    decide(rita, job_id, result["dropped"][0], "reset")
    assert [name for _, name, _ in found()] == ["aspirin", "no fever"]
