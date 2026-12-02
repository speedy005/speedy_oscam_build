"""Isolated API tests for confirmed toolchain removal."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import toolchains


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(toolchains.router)
    return TestClient(app)


def test_missing_confirmation_rejected(client, monkeypatch):
    calls = []

    def fake_remove(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Removal must not be called")

    monkeypatch.setattr(toolchains, "remove_toolchain", fake_remove)

    response = client.delete("/api/toolchains/test_arm")

    assert response.status_code == 400
    assert calls == []


def test_false_confirmation_rejected(client, monkeypatch):
    calls = []

    def fake_remove(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Removal must not be called")

    monkeypatch.setattr(toolchains, "remove_toolchain", fake_remove)

    response = client.delete("/api/toolchains/test_arm?confirmed=false")

    assert response.status_code == 400
    assert calls == []


def test_confirmed_removal_calls_service(client, monkeypatch):
    calls = []

    def fake_remove(toolchain_id, *, confirmed=False):
        calls.append((toolchain_id, confirmed))
        return {"toolchain_id": toolchain_id, "removed": True}

    monkeypatch.setattr(toolchains, "remove_toolchain", fake_remove)

    response = client.delete("/api/toolchains/test_arm?confirmed=true")

    assert response.status_code == 200
    assert response.json() == {
        "toolchain_id": "test_arm",
        "removed": True,
    }
    assert calls == [("test_arm", True)]


def test_invalid_toolchain_returns_400(client, monkeypatch):
    def fake_remove(*args, **kwargs):
        raise ValueError("Unbekannte Toolchain")

    monkeypatch.setattr(toolchains, "remove_toolchain", fake_remove)

    response = client.delete("/api/toolchains/unknown?confirmed=true")

    assert response.status_code == 400
    assert "Unbekannte Toolchain" in response.json()["detail"]


def test_filesystem_error_returns_500(client, monkeypatch):
    def fake_remove(*args, **kwargs):
        raise OSError("simulierter Dateisystemfehler")

    monkeypatch.setattr(toolchains, "remove_toolchain", fake_remove)

    response = client.delete("/api/toolchains/test_arm?confirmed=true")

    assert response.status_code == 500
    assert "konnte nicht entfernt werden" in response.json()["detail"]
