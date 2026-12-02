import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import language_manager as lm


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(lm, "DATA_DIR", tmp_path)
    monkeypatch.setattr(lm, "SETTINGS_FILE", tmp_path / "settings.json")
    return TestClient(app)


def test_get_language_uses_browser_header(client):
    response = client.get(
        "/api/settings/language",
        headers={"Accept-Language": "de-DE,de;q=0.9,en;q=0.8"},
    )
    assert response.status_code == 200
    assert response.json()["language"] == "de"
    assert response.json()["source"] == "browser"


def test_put_language(client):
    response = client.put(
        "/api/settings/language",
        json={"language": "fr"},
    )
    assert response.status_code == 200
    assert response.json()["language"] == "fr"
    assert response.json()["source"] == "user"


def test_get_respects_manual_language(client):
    client.put("/api/settings/language", json={"language": "nl"})
    response = client.get(
        "/api/settings/language",
        headers={"Accept-Language": "de-DE"},
    )
    assert response.status_code == 200
    assert response.json()["language"] == "nl"


def test_delete_language_resets_selection(client):
    client.put("/api/settings/language", json={"language": "it"})
    response = client.delete("/api/settings/language")
    assert response.status_code == 200
    assert response.json()["language"] == "en"
    assert response.json()["source"] == "default"


def test_invalid_language_returns_422(client):
    response = client.put(
        "/api/settings/language",
        json={"language": "xx"},
    )
    assert response.status_code == 422


def test_unknown_payload_field_is_rejected(client):
    response = client.put(
        "/api/settings/language",
        json={"language": "de", "extra": True},
    )
    assert response.status_code == 422
