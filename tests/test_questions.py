"""Questions about one note and across notes, with a fake model."""
import json
from threading import Event, Thread

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.providers.base import Completion, ProviderError
from app.providers.fake import FakeProvider
from app.repositories.store import Store
from app.schema import Item
from app.services import answering
from app.services.answering import NoteItems, list_names
from app.services.auth import hash_key, new_key
from app.workflows.extraction import ExtractionResult, check

NOTE = "He has hypertension and takes warfarin. No fever."
GOOD = json.dumps({"answerable": True, "answer": "Warfarin.", "quotes": ["takes warfarin"]})
MADE_UP = json.dumps({"answerable": True, "answer": "Aspirin.", "quotes": ["takes aspirin"]})


def item(category, name, status="present", evidence=None) -> Item:
    return Item(category=category, name=name, status=status, evidence=evidence or name)


def find(*conditions) -> str:
    return json.dumps({"kind": "find", "conditions": conditions})


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "app.db")
    yield store
    store.close()


@pytest.fixture
def ask(store):
    """Set up two users and a reviewer with three notes; returns ask(name, path, *replies)."""
    keys = {name: new_key() for name in ("alice", "bob", "rita")}
    for name, key in keys.items():
        store.add_user(name, "reviewer" if name == "rita" else "user", hash_key(key))
    ids = {user.name: user.id for user in store.users()}
    notes = [
        ("alice", NOTE, [item("diagnosis", "hypertension"), item("medication", "warfarin"),
                         item("abnormal_finding", "fever", "negated")]),
        ("alice", "Hypertension in the past, on aspirin.",
         [item("diagnosis", "Hypertension", "history"), item("medication", "aspirin")]),
        ("bob", "Takes warfarin.", [item("medication", "warfarin")]),
    ]
    store.notes = []
    for owner, text, items in notes:
        job_id = store.add(text, ids[owner])
        store.succeed(job_id, ExtractionResult(check(items, text), 1, 1))
        store.notes.append(job_id)
    provider = FakeProvider()
    app = create_app(provider, store)

    def ask(name, path, *replies, question="What does he take?"):
        provider.replies, provider.calls = list(replies), []
        client = TestClient(app, headers={"Authorization": f"Bearer {keys[name]}"})
        ask.calls = provider.calls
        return client.post(path, json={"question": question})

    ask.app, ask.provider, ask.keys = app, provider, keys
    return ask


def note_url(store, index=0) -> str:
    return f"/v1/extractions/{store.notes[index]}/questions"


def test_answer_comes_with_located_quotes(store, ask):
    reply = ask("alice", note_url(store), GOOD).json()
    assert (reply["outcome"], reply["answer"]) == ("answered", "Warfarin.")
    start, end = reply["quotes"][0]["spans"][0]
    assert NOTE[start:end] == "takes warfarin" and reply["usage"]["calls"] == 1
    assert NOTE in ask.calls[0][1] and "What does he take?" in ask.calls[0][1]


def test_made_up_quote_is_asked_again(store, ask):
    reply = ask("alice", note_url(store), MADE_UP, GOOD).json()
    assert (reply["outcome"], reply["usage"]["calls"]) == ("answered", 2)


def test_untraceable_answer_is_withheld(store, ask):
    response = ask("alice", note_url(store), MADE_UP, MADE_UP)
    assert response.json()["outcome"] == "untraceable" and "Aspirin" not in response.text


def test_answer_without_a_quote_is_rejected(store, ask):
    empty = json.dumps({"answerable": True, "answer": "Aspirin.", "quotes": [" "]})
    assert ask("alice", note_url(store), empty, GOOD).json()["answer"] == "Warfarin."


def test_question_the_note_does_not_answer(store, ask):
    reply = ask("alice", note_url(store), json.dumps({"answerable": False})).json()
    assert (reply["outcome"], reply["answer"], reply["quotes"]) == ("not_in_note", "", [])


def test_other_peoples_notes_cannot_be_asked_about(store, ask):
    assert ask("bob", note_url(store), GOOD).status_code == 404 and not ask.calls
    assert ask("rita", note_url(store), GOOD).status_code == 200


@pytest.mark.parametrize("question", ["", "  ", "x" * 501])
def test_bad_questions_never_reach_the_model(store, ask, question):
    for path in (note_url(store), "/v1/questions"):
        assert ask("alice", path, GOOD, question=question).status_code == 422 and not ask.calls


def test_model_failure_is_reported(store, ask):
    response = ask("alice", note_url(store), ProviderError("DeepSeek call failed (APITimeoutError)"))
    assert response.status_code == 502 and "APITimeoutError" in response.json()["detail"]


def test_search_needs_every_condition(store, ask):
    plan = find({"label": "high blood pressure", "names": ["hypertension"]},
                {"label": "blood thinner", "names": ["warfarin", "Warfarin", "not in the list"]})
    reply = ask("rita", "/v1/questions", plan).json()
    assert [m["id"] for m in reply["matches"]] == [store.notes[0]] and reply["searched"] == 3
    assert [i["name"] for i in reply["matches"][0]["items"]] == ["hypertension", "warfarin"]
    assert reply["conditions"][1]["names"] == ["warfarin"]
    assert "He has" not in ask.calls[0][1]  # only item names are sent, not the notes


def test_search_by_status_category_and_absence(store, ask):
    def matches(**condition):
        reply = ask("rita", "/v1/questions", find({"label": "x"} | condition)).json()
        return [store.notes.index(m["id"]) for m in reply["matches"]]

    assert matches(names=["hypertension"]) == [1, 0]
    assert matches(names=["hypertension"], statuses=["history"]) == [1]
    assert matches(names=["fever"]) == [] and matches(names=["fever"], statuses=["negated"]) == [0]
    assert matches(category="diagnosis") == [1, 0] and matches(category="diagnosis", match="lacks") == [2]
    assert matches(names=[]) == []


def test_users_search_only_their_own_notes(store, ask):
    reply = ask("bob", "/v1/questions", find({"label": "x", "names": ["hypertension", "warfarin"]})).json()
    assert reply["searched"] == 1 and [m["id"] for m in reply["matches"]] == [store.notes[2]]
    assert "hypertension" not in ask.calls[0][1]


def test_counts_notes_once_per_name(store, ask):
    reply = ask("rita", "/v1/questions", json.dumps({"kind": "count", "count_category": "medication"})).json()
    assert [(c["name"], c["notes"]) for c in reply["counts"]] == [("warfarin", 2), ("aspirin", 1)]


def test_counts_names_for_the_same_thing_together(store, ask):
    groups = [{"label": "blood thinner", "names": ["Warfarin", "aspirin", "unknown"]},
              {"label": "other", "names": ["aspirin"]}]
    plan = json.dumps({"kind": "count", "count_category": "medication", "count_groups": groups})
    reply = ask("rita", "/v1/questions", plan).json()
    assert reply["counts"] == [{"name": "blood thinner", "notes": 3, "names": ["aspirin", "warfarin"]}]
    groups[0]["names"] = ["aspirin"]  # a group with one name in use keeps that name
    plan = json.dumps({"kind": "count", "count_category": "medication", "count_groups": groups})
    reply = ask("rita", "/v1/questions", plan).json()
    assert [(c["name"], c["notes"]) for c in reply["counts"]] == [("warfarin", 2), ("aspirin", 1)]


def test_unsupported_question_explains_why(store, ask):
    reply = ask("rita", "/v1/questions", json.dumps({"kind": "unsupported", "reason": "No ages"})).json()
    assert (reply["kind"], reply["reason"], reply["matches"]) == ("unsupported", "No ages", [])


def test_search_uses_reviewed_items(store, ask):
    rita = next(u.id for u in store.users() if u.name == "rita")
    stored, _ = store.review_state(store.notes[2])
    store.review_item(store.notes[2], stored[0].id, rita, "remove")
    reply = ask("rita", "/v1/questions", find({"label": "x", "names": ["warfarin"]})).json()
    assert [m["id"] for m in reply["matches"]] == [store.notes[0]]


def test_nothing_to_search(store, ask):
    key = new_key()
    store.add_user("new", "user", hash_key(key))
    ask.keys["new"] = key
    assert ask("new", "/v1/questions", GOOD).status_code == 409 and not ask.calls


def test_rare_names_are_left_out_when_there_are_too_many(monkeypatch):
    monkeypatch.setattr(answering, "MAX_NAMES", 1)
    notes = [NoteItems("1", "", [item("medication", "rare"), item("medication", "Common")]),
             NoteItems("2", "", [item("medication", "common")])]
    assert list_names(notes) == ({"medication": ["Common"]}, True)


def test_too_many_questions_at_once(store, ask, monkeypatch):
    started, release = [Event() for _ in range(4)], Event()
    waiting = iter(started)

    def slow(system, user):
        next(waiting).set()
        assert release.wait(5)
        return Completion(GOOD)

    monkeypatch.setattr(ask.provider, "complete", slow)
    client = TestClient(ask.app, headers={"Authorization": f"Bearer {ask.keys['alice']}"})
    body = {"question": "What?"}
    threads = [Thread(target=client.post, args=(note_url(store),), kwargs={"json": body}) for _ in started]
    for thread in threads:
        thread.start()
    assert all(event.wait(5) for event in started)
    assert client.post(note_url(store), json=body).status_code == 503
    release.set()
    for thread in threads:
        thread.join(5)
