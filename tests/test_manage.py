import sys

import pytest

import manage
from app.core.config import Settings
from app.repositories.store import Store
from app.services.auth import hash_key


@pytest.fixture
def path(tmp_path, monkeypatch):
    path = tmp_path / "app.db"
    monkeypatch.setattr(manage, "load_settings", lambda: Settings(database_path=path))
    return path


def command(monkeypatch, capsys, *args) -> str:
    monkeypatch.setattr(sys, "argv", ["manage.py", *args])
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
    manage.main()
    return capsys.readouterr().out


def test_key_lifecycle(path, monkeypatch, capsys):
    service = Store(path)
    service.claim()  # keys can be managed while the service runs

    first = command(monkeypatch, capsys, "add", "alice").split()[-1]
    user = service.find_user(hash_key(first))
    assert (user.name, user.role) == ("alice", "user")
    assert first.encode() not in path.read_bytes()

    second = command(monkeypatch, capsys, "rotate", "alice").split()[-1]
    assert service.find_user(hash_key(first)) is None
    assert service.find_user(hash_key(second)).id == user.id

    command(monkeypatch, capsys, "disable", "alice")
    assert service.find_user(hash_key(second)) is None
    listing = command(monkeypatch, capsys, "list")
    assert "alice | user | disabled" in listing and "mra_" not in listing
    service.close()


def test_reviewer_role(path, monkeypatch, capsys):
    command(monkeypatch, capsys, "add", "carol", "--role", "reviewer")
    assert "carol | reviewer | active" in command(monkeypatch, capsys, "list")


@pytest.mark.parametrize("args, message", [
    (("add", "alice"), "already exists"),
    (("add", " "), "must not be empty"),
    (("rotate", "nobody"), "No user named"),
    (("disable", "nobody"), "No user named"),
])
def test_mistakes_are_explained(path, monkeypatch, capsys, args, message):
    command(monkeypatch, capsys, "add", "alice")
    with pytest.raises(SystemExit, match=message):
        command(monkeypatch, capsys, *args)
