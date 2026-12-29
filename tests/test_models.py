"""Choosing a model and using one's own key, with fake models."""
import json

import pytest
from fastapi.testclient import TestClient
from test_api import FOUND, NOTE, URL, BlockedProvider, finish, login

from app.api.main import create_app
from app.core.config import DEEPSEEK, MODELS, ModelConfig, load_models
from app.providers.catalog import Catalog
from app.providers.fake import FakeProvider
from app.repositories.store import Store

KEY = "sk-users-own-key"
OTHER = ModelConfig(id="other", label="Other", base_url="https://other.example/v1", model="other-1")
ANSWER = json.dumps({"answerable": True, "answer": "Aspirin.", "quotes": ["took aspirin"]})


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "app.db")
    yield store
    store.close()


class Setup:
    """DeepSeek has a shared key, Other does not. Records which model and key each request used."""

    def __init__(self, store, *replies):
        self.used = []
        self.replies = replies
        self.client = TestClient(
            create_app(store=store, catalog=Catalog((DEEPSEEK.with_key("shared"), OTHER), self.build)),
            headers=login(store))

    def build(self, config):
        provider = FakeProvider(*self.replies)
        complete = provider.complete

        def record(system, user):
            self.used.append((config.id, config.api_key))
            self.name = config.model
            return complete(system, user)

        provider.complete = record
        return provider


@pytest.mark.parametrize(("headers", "used"), [
    ({}, ("deepseek", "shared")),
    ({"X-Model-Key": KEY}, ("deepseek", KEY)),
    ({"X-Model": "other", "X-Model-Key": KEY}, ("other", KEY)),
])
def test_chosen_model_and_key_are_used(store, headers, used):
    setup = Setup(store, FOUND, ANSWER)
    job = finish(setup.client, setup.client.post(URL, json={"note": NOTE}, headers=headers).json()["id"])
    assert job["status"] == "succeeded" and setup.used == [used]
    setup.replies = (ANSWER,)
    if headers:
        reply = setup.client.post(f"{URL}/{job['id']}/questions", json={"question": "What?"}, headers=headers)
        assert reply.json()["outcome"] == "answered" and setup.used[-1] == used


@pytest.mark.parametrize(("headers", "status"), [
    ({"X-Model": "other"}, 400), ({"X-Model": "nope"}, 400), ({"X-Model-Key": "has space"}, 422),
    ({"X-Model-Key": "x" * 301}, 422),
])
def test_unusable_choices_are_rejected(store, headers, status):
    setup = Setup(store, FOUND)
    response = setup.client.post(URL, json={"note": NOTE}, headers=headers)
    assert response.status_code == status and store.queued() == [] and setup.used == []
    assert headers.get("X-Model-Key", "-") not in response.text


def test_another_model_name_needs_an_own_key(store):
    setup = Setup(store, FOUND)
    send = lambda **headers: setup.client.post(URL, json={"note": NOTE}, headers=headers)  # noqa: E731
    refused = send(**{"X-Model-Name": "expensive"})
    assert refused.status_code == 400 and "own API key" in refused.text and store.queued() == []
    job = finish(setup.client, send(**{"X-Model-Name": "expensive", "X-Model-Key": KEY}).json()["id"])
    assert job["status"] == "succeeded" and setup.name == "expensive" and setup.used == [("deepseek", KEY)]
    finish(setup.client, send().json()["id"])
    assert setup.name == DEEPSEEK.model


def test_models_are_listed_without_keys(store):
    response = Setup(store).client.get("/v1/models")
    assert [(m["id"], m["host"], m["has_shared_key"]) for m in response.json()] == [
        ("deepseek", "api.deepseek.com", True), ("other", "other.example", False)]
    assert '"shared"' not in response.text


def test_own_key_is_never_stored(store, tmp_path):
    setup = Setup(store, FOUND)
    response = setup.client.post(URL, json={"note": NOTE}, headers={"X-Model-Key": KEY})
    finish(setup.client, response.json()["id"])
    assert setup.used == [("deepseek", KEY)]
    assert all(KEY.encode() not in path.read_bytes() for path in tmp_path.iterdir() if path.suffix != ".lock")


def test_restart_does_not_charge_the_shared_key_for_an_own_key_job(store):
    own = store.add(NOTE, None, "deepseek", own_key=True)
    shared = store.add(NOTE, None, "deepseek")
    removed = store.add(NOTE, None, "removed-model")
    setup = Setup(store, FOUND)
    setup.client.headers.update(login(store, "rita", "reviewer"))
    assert finish(setup.client, shared)["status"] == "succeeded"
    assert "submit it again" in finish(setup.client, own)["error"]
    assert "not available" in finish(setup.client, removed)["error"]
    assert setup.used == [("deepseek", "shared")]


def test_waiting_jobs_keep_their_own_key(store):
    blocked, used = BlockedProvider(), []

    def build(config):
        used.append(config.api_key)
        return blocked

    app = create_app(store=store, catalog=Catalog((OTHER,), build), workers=1)
    client = TestClient(app, headers=login(store))
    ids = [client.post(URL, json={"note": NOTE}, headers={"X-Model-Key": key}).json()["id"]
           for key in ("first", "second")]
    blocked.release.set()
    assert [finish(client, i)["status"] for i in ids] == ["succeeded"] * 2 and used == ["first", "second"]


@pytest.mark.parametrize("url", ["http://other.example", "ftp://x", "other.example", "http://192.168.0.5:1"])
def test_unencrypted_addresses_are_refused(url):
    with pytest.raises(ValueError, match="https"):
        ModelConfig(id="x", label="X", base_url=url, model="x")


def test_local_model_needs_no_key():
    local = ModelConfig(id="local", label="L", base_url="http://localhost:1/v1", model="m", needs_key=False)
    choice = Catalog((local,), lambda config: FakeProvider()).choose("local", key=KEY)
    assert not choice.own_key


def test_included_models_are_valid():
    models = [DEEPSEEK, *load_models(MODELS)]
    assert len({m.id for m in models}) == len({m.key_env for m in models}) == len(models)
    # A personal key such as OPENAI_API_KEY on the computer must not become a shared key by accident
    assert all(m.key_env.startswith("SHARED_") for m in models[1:])


def test_models_file(tmp_path):
    path = tmp_path / "models.json"
    entry = OTHER.model_dump()
    path.write_text(json.dumps([entry]), encoding="utf-8")
    assert load_models(path) == [OTHER]
    path.write_text(json.dumps([entry | {"api_key": KEY}]), encoding="utf-8")
    with pytest.raises(ValueError, match="key_env") as caught:
        load_models(path)
    assert KEY not in str(caught.value)
