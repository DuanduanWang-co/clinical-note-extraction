"""Codes from submission to sign-off, with a fake model and a small library."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.providers.base import ProviderError
from app.providers.fake import FakeProvider
from app.repositories.codes import CodeLibrary, write_library
from app.repositories.store import Store
from app.services.auth import hash_key, new_key

URL = "/v1/extractions"
NOTE = "He has high blood pressure and asthma. No diabetes. Takes aspirin. Mother had cancer."


def found(category, name, status, evidence):
    return {"category": category, "name": name, "status": status, "evidence": evidence}


ITEMS = json.dumps({"items": [
    found("diagnosis", "high blood pressure", "present", "high blood pressure"),
    found("diagnosis", "asthma", "history", "asthma"),
    found("diagnosis", "diabetes", "negated", "No diabetes"),
    found("diagnosis", "cancer", "family", "Mother had cancer"),
    found("medication", "aspirin", "present", "Takes aspirin")]})
TERMS = json.dumps({"diagnoses": [{"id": 0, "terms": ["hypertension"]}]})
CHOICES = json.dumps({"choices": [{"id": 0, "code": "I10"}, {"id": 1, "code": "made up"}]})


@pytest.fixture
def library(tmp_path):
    codes = [("I10", "Essential (primary) hypertension", 0), ("I15.0", "Renovascular hypertension", 0),
             ("J45.909", "Unspecified asthma, uncomplicated", 0), ("S05.3", "Laceration of eye", 1)]
    write_library(tmp_path / "codes.db", "2027", codes, [(code, title) for code, title, _ in codes])
    return CodeLibrary(tmp_path / "codes.db")


@pytest.fixture
def service(tmp_path, library):
    """Returns open(*replies), which submits the note and gives (reviewer, finished job, fake model)."""
    stores = []

    def open_service(*replies, library=library):
        store = Store(tmp_path / f"app{len(stores)}.db")
        stores.append(store)
        key, provider = new_key(), FakeProvider(*replies)
        store.add_user("rita", "reviewer", hash_key(key))
        client = TestClient(create_app(provider, store, library=library),
                            headers={"Authorization": f"Bearer {key}"})
        job_id = client.post(URL, json={"note": NOTE}).json()["id"]
        for _ in range(500):
            job = client.get(f"{URL}/{job_id}").json()
            if job["finished_at"]:
                return client, job, provider
            time.sleep(0.01)
        raise AssertionError("The job did not finish")

    yield open_service
    for store in stores:
        store.close()


def item(job, name):
    return next(i for i in job["result"]["items"] if i["current"]["name"] == name)


def decide(client, job, name, code):
    return client.post(f"{URL}/{job['id']}/items/{item(job, name)['id']}/code", json={"code": code})


def test_only_the_patients_diagnoses_are_sent(service):
    _, job, provider = service(ITEMS, TERMS, CHOICES)
    assert [entry["name"] for entry in json.loads(provider.calls[1][1])] == ["high blood pressure", "asthma"]
    coding = item(job, "high blood pressure")["coding"]
    assert (coding["state"], coding["code"]["code"]) == ("suggested", "I10")
    assert {c["code"] for c in coding["candidates"]} == {"I10", "I15.0"}
    assert item(job, "asthma")["coding"]["state"] == "none"  # the made-up code is not used
    assert all(item(job, name)["coding"] is None for name in ("diabetes", "cancer", "aspirin"))
    assert job["result"]["calls"] == 3 and job["result"]["code_notice"] is None
    assert job["prompts"]["codes"] == "ICD-10-CM 2027" and job["prompts"]["code_terms"]


@pytest.mark.parametrize("replies", [(ProviderError("offline"),), (TERMS, ProviderError("offline"))])
def test_extraction_survives_a_coding_failure(service, replies):
    _, job, _ = service(ITEMS, *replies)
    assert job["status"] == "succeeded" and len(job["result"]["items"]) == 5
    assert "offline" in job["result"]["code_notice"]
    assert job["result"]["needs_review"] is False and job["result"]["notices"] == []


def test_extraction_survives_a_broken_library(service, library, capture):
    library.search = None
    _, job, _ = service(ITEMS, TERMS)
    assert job["status"] == "succeeded" and "internal error" in job["result"]["code_notice"]
    assert "coding_error" in capture.getvalue() and "blood pressure" not in capture.getvalue()


def test_without_a_library_nothing_is_suggested(service):
    client, job, provider = service(ITEMS, library=None)
    assert len(provider.calls) == 1 and item(job, "asthma")["coding"]["state"] == "none"
    assert client.get("/v1/me").json()["codes"] is None
    assert decide(client, job, "asthma", "I10").status_code == 409
    assert client.post("/v1/codes/search", json={"query": "asthma"}).status_code == 409


def test_confirm_change_and_clear(service):
    client, job, _ = service(ITEMS, TERMS, CHOICES)
    for code, state in (("I10", "confirmed"), ("I15.0", "confirmed"), (None, "cleared")):
        job = decide(client, job, "high blood pressure", code).json()
        coding = item(job, "high blood pressure")["coding"]
        assert (coding["state"], coding["code"] and coding["code"]["code"]) == (state, code)
        assert coding["reviewed_by"] == "rita"
    history = job["result"]["history"]
    assert [(h["action"], h["code"] and h["code"]["code"]) for h in history] == [
        ("code", "I10"), ("code", "I15.0"), ("code", None)]
    assert item(job, "high blood pressure")["state"] == "auto"  # the item itself was not decided


def test_renaming_an_item_discards_its_code(service):
    client, job, _ = service(ITEMS, TERMS, CHOICES)
    job = decide(client, job, "high blood pressure", "I10").json()
    target = f"{URL}/{job['id']}/items/{item(job, 'high blood pressure')['id']}/review"
    edited = found("diagnosis", "blood pressure", "present", "high blood pressure")
    job = client.post(target, json={"action": "edit", "item": edited}).json()
    assert item(job, "blood pressure")["coding"]["state"] == "none"
    job = client.post(target, json={"action": "reset"}).json()
    assert item(job, "high blood pressure")["coding"]["state"] == "confirmed"


def test_a_new_code_reopens_the_review(service, monkeypatch):
    monkeypatch.setattr("app.repositories.store.now", lambda: "2026-01-01T00:00:00+00:00")  # order, not time
    client, job, _ = service(ITEMS, TERMS, CHOICES)

    def signed_off(body):
        listed = client.get(URL).json()["extractions"][0]["review_complete"]
        assert listed == body["result"]["review_complete"]
        return listed

    complete = f"{URL}/{job['id']}/complete"
    assert signed_off(client.post(complete).json())
    assert not signed_off(decide(client, job, "asthma", "J45.909").json())
    assert signed_off(client.post(complete).json())


@pytest.mark.parametrize("name, code, status", [
    ("asthma", "Z99", 422), ("asthma", "i10 OR 1", 422), ("diabetes", "I10", 409), ("aspirin", "I10", 409)])
def test_unsuitable_codes_are_refused(service, name, code, status):
    client, job, _ = service(ITEMS, TERMS, CHOICES)
    assert decide(client, job, name, code).status_code == status


def test_unknown_item_and_role(service, tmp_path):
    client, job, _ = service(ITEMS, TERMS, CHOICES)
    assert client.post(f"{URL}/{job['id']}/items/999/code", json={"code": "I10"}).status_code == 404
    store = Store(tmp_path / "app0.db")
    key = new_key()
    store.add_user("uma", "user", hash_key(key))
    other = {"Authorization": f"Bearer {key}"}
    mine = client.post(URL, json={"note": NOTE}, headers=other).json()["id"]
    assert client.post(f"{URL}/{mine}/items/1/code", json={"code": None}, headers=other).status_code == 403
    store.close()


def test_search(service):
    client, _, _ = service(ITEMS, TERMS, CHOICES)
    result = client.post("/v1/codes/search", json={"query": "eye laceration"}).json()
    assert result == [{"code": "S05.3", "title": "Laceration of eye", "extension": True}]
    assert client.post("/v1/codes/search", json={"query": " "}).status_code == 422
    anonymous = client.post("/v1/codes/search", json={"query": "x"}, headers={"Authorization": ""})
    assert anonymous.status_code == 401
