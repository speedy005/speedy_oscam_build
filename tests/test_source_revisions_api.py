"""API tests for managed Git revision discovery."""

from fastapi.testclient import TestClient

from app.api.schemas.source import SourceInfo, SourceType
from app.services.source_manager.checkout import SourceCheckoutError
from app.services.source_manager.registry import SourceRegistryError
from app.api.routes import sources as sources_routes
from app.main import app


def test_revisions_api_returns_branches_and_tags(monkeypatch):
    source = SourceInfo(
        id="oscam-test",
        name="oscam-test",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path="/managed/oscam-test",
        status="ready",
    )

    monkeypatch.setattr(
        sources_routes,
        "get_source",
        lambda source_id: source,
    )
    monkeypatch.setattr(
        sources_routes,
        "list_git_revisions",
        lambda selected: {
            "branches": ["main", "development"],
            "remote_branches": ["origin/main", "origin/development"],
            "tags": ["v1.0"],
        },
    )

    expected_commit = "a" * 40
    monkeypatch.setattr(
        sources_routes,
        "get_git_head_commit",
        lambda checkout_path: expected_commit,
    )

    with TestClient(app) as client:
        response = client.get("/api/sources/oscam-test/revisions")

    assert response.status_code == 200
    assert response.json() == {
        "branches": ["main", "development"],
        "remote_branches": ["origin/main", "origin/development"],
        "tags": ["v1.0"],
        "head_commit": expected_commit,
    }


def test_revisions_api_returns_404_for_unknown_source(monkeypatch):
    def missing_source(source_id):
        raise SourceRegistryError("Quelle wurde nicht gefunden.")

    monkeypatch.setattr(
        sources_routes,
        "get_source",
        missing_source,
    )

    with TestClient(app) as client:
        response = client.get("/api/sources/missing/revisions")

    assert response.status_code == 404


def test_revisions_api_returns_409_without_checkout(monkeypatch):
    source = SourceInfo(
        id="oscam-new",
        name="oscam-new",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
    )

    monkeypatch.setattr(
        sources_routes,
        "get_source",
        lambda source_id: source,
    )

    def missing_checkout(selected):
        raise SourceCheckoutError(
            "Für diese Quelle existiert noch kein Checkout."
        )

    monkeypatch.setattr(
        sources_routes,
        "list_git_revisions",
        missing_checkout,
    )

    with TestClient(app) as client:
        response = client.get("/api/sources/oscam-new/revisions")

    assert response.status_code == 409
    assert "noch kein Checkout" in response.json()["detail"]


def test_switch_source_revision_api_status_codes(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.api.routes import sources as sources_route
    from app.api.schemas.source import SourceInfo, SourceType
    from app.services.source_manager.checkout import SourceCheckoutError
    from app.services.source_manager.registry import SourceRegistryError

    source = SourceInfo(
        id="oscam-api-switch",
        name="oscam-api-switch",
        source_type=SourceType.GIT,
        url="https://example.invalid/oscam.git",
        checkout_path="/tmp/oscam-api-switch",
        status="ready",
        revision="branch:development",
    )

    calls = []

    def successful_switch(source_id, revision):
        calls.append((source_id, revision))
        return ("branch", "development")

    monkeypatch.setattr(
        sources_route,
        "switch_registered_source_revision",
        successful_switch,
    )
    monkeypatch.setattr(
        sources_route,
        "get_source",
        lambda source_id: source,
    )

    with TestClient(app) as client:
        url = f"/api/sources/{source.id}/revision"
        payload = {"revision": "branch:development"}

        response = client.post(url, json=payload)
        assert response.status_code == 200, response.text
        assert response.json()["revision"] == "branch:development"
        assert calls == [(source.id, "branch:development")]

        def missing_source(source_id, revision):
            raise SourceRegistryError(
                f"Quelle '{source_id}' wurde nicht gefunden."
            )

        monkeypatch.setattr(
            sources_route,
            "switch_registered_source_revision",
            missing_source,
        )
        response = client.post(url, json=payload)
        assert response.status_code == 404, response.text

        def blocked_switch(source_id, revision):
            raise SourceCheckoutError(
                "Git-Arbeitsverzeichnis enthält lokale Änderungen."
            )

        monkeypatch.setattr(
            sources_route,
            "switch_registered_source_revision",
            blocked_switch,
        )
        response = client.post(url, json=payload)
        assert response.status_code == 409, response.text

        def registry_failure(source_id, revision):
            raise SourceRegistryError(
                "Git wurde umgeschaltet, aber die Registry "
                "konnte nicht aktualisiert werden."
            )

        monkeypatch.setattr(
            sources_route,
            "switch_registered_source_revision",
            registry_failure,
        )
        response = client.post(url, json=payload)
        assert response.status_code == 503, response.text


def test_switch_source_revision_api_rejects_invalid_input(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.api.routes import sources as sources_route

    calls = []

    def unexpected_switch(source_id, revision):
        calls.append((source_id, revision))
        raise AssertionError("Ungültige Eingabe erreichte den Git-Service.")

    monkeypatch.setattr(
        sources_route,
        "switch_registered_source_revision",
        unexpected_switch,
    )

    url = "/api/sources/oscam-api-switch/revision"

    invalid_payloads = [
        {},
        {"revision": ""},
        {"revision": "x" * 256},
        {"revision": None},
        {"revision": 123},
        {"revision": ["main"]},
    ]

    with TestClient(app) as client:
        for payload in invalid_payloads:
            response = client.post(url, json=payload)
            assert response.status_code == 422, (
                payload,
                response.status_code,
                response.text,
            )

    assert calls == []


def test_update_preview_api_returns_200(monkeypatch):
    source = SourceInfo(
        id="oscam-test",
        name="oscam-test",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path="/managed/oscam-test",
        status="ready",
        commit_hash="a" * 40,
    )

    monkeypatch.setattr(
        sources_routes, "get_source", lambda source_id: source
    )

    def fake_preview(selected):
        assert selected.id == "oscam-test"
        return {
            "source_id": selected.id,
            "checkout_path": selected.checkout_path,
            "head_commit": "a" * 40,
            "status": "ready_for_update_check",
            "branch": "main",
            "tracking_branch": "origin/main",
            "remote_commit": "b" * 40,
            "ahead": 0,
            "behind": 1,
            "update_status": "fast_forward_available",
        }

    monkeypatch.setattr(
        sources_routes, "preview_git_update", fake_preview
    )

    response = TestClient(app).get(
        "/api/sources/oscam-test/update-preview"
    )

    assert response.status_code == 200
    data = response.json()
    assert data["source_id"] == "oscam-test"
    assert data["head_commit"] == "a" * 40
    assert data["remote_commit"] == "b" * 40
    assert data["ahead"] == 0
    assert data["behind"] == 1
    assert data["update_status"] == "fast_forward_available"


def test_update_preview_api_returns_404(monkeypatch):
    def missing_source(source_id):
        raise SourceRegistryError("Quelle wurde nicht gefunden.")

    monkeypatch.setattr(
        sources_routes, "get_source", missing_source
    )

    response = TestClient(app).get(
        "/api/sources/unknown/update-preview"
    )

    assert response.status_code == 404


def test_update_preview_api_returns_409(monkeypatch):
    source = SourceInfo(
        id="oscam-test",
        name="oscam-test",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path="/managed/oscam-test",
        status="ready",
    )

    monkeypatch.setattr(
        sources_routes, "get_source", lambda source_id: source
    )

    def blocked_preview(selected):
        raise SourceCheckoutError(
            "Lokale Änderungen verhindern die Update-Vorschau."
        )

    monkeypatch.setattr(
        sources_routes, "preview_git_update", blocked_preview
    )

    response = TestClient(app).get(
        "/api/sources/oscam-test/update-preview"
    )

    assert response.status_code == 409
    assert "Lokale Änderungen" in response.json()["detail"]
