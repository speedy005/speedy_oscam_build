import pytest
from fastapi.testclient import TestClient

from app.api.routes import sources
from app.api.schemas.source import SourceInfo, SourceType
from app.services.source_manager.checkout import SourceCheckoutError
from app.services.source_manager.registry import SourceRegistryError


@pytest.fixture
def client():
    from app.main import app
    from app.api.routes import builds
    from app.core.build_runtime import managed_build_runtime
    from app.core import config

    assert builds.get_bound_runtime() is None

    with managed_build_runtime(
        config,
        on_stopped=builds.unbind_runtime,
    ) as runtime:
        builds.bind_runtime(runtime)

        assert builds.get_bound_runtime() is runtime
        assert runtime.tasks.snapshot().accepting

        with TestClient(app) as test_client:
            yield test_client

    assert builds.get_bound_runtime() is None

    snapshot = runtime.tasks.snapshot()

    assert not snapshot.accepting
    assert not snapshot.reserved
    assert not snapshot.active

    print("PASS: Managed API runtime stopped cleanly")


def test_checkout_api_success(client, monkeypatch):
    source = SourceInfo(
        id="oscam-test",
        name="oscam-test",
        source_type=SourceType.GIT,
        url="https://example.org/oscam.git",
        checkout_path="/managed/oscam-test",
        status="ready",
    )

    monkeypatch.setattr(
        sources,
        "checkout_registered_source",
        lambda source_id, *, url_precheck, command_runner: source,
    )

    response = client.post("/api/sources/oscam-test/checkout")

    assert response.status_code == 200
    assert response.json()["id"] == "oscam-test"
    assert response.json()["status"] == "ready"
    assert response.json()["checkout_path"] == "/managed/oscam-test"


@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (SourceCheckoutError("Checkout already exists"), 409),
        (SourceRegistryError("Quelle 'missing' wurde nicht gefunden."), 404),
        (SourceRegistryError("Registry write failed"), 503),
    ],
)
def test_checkout_api_errors(client, monkeypatch, error, expected_status):
    def failed_checkout(source_id, *, url_precheck, command_runner):
        assert callable(command_runner)
        raise error

    monkeypatch.setattr(
        sources,
        "checkout_registered_source",
        failed_checkout,
    )

    response = client.post("/api/sources/oscam-test/checkout")

    assert response.status_code == expected_status
    assert response.json()["detail"] == str(error)


@pytest.mark.productive_runtime_access
def test_checkout_api_requires_managed_runtime(monkeypatch):
    from app.main import app
    from app.api.routes import builds

    assert builds.get_bound_runtime() is None

    calls = []

    def forbidden_checkout(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError(
            "Checkout executed without managed runtime"
        )

    monkeypatch.setattr(
        sources,
        "checkout_registered_source",
        forbidden_checkout,
    )

    import asyncio
    import httpx

    async def request_without_runtime():
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            return await asyncio.wait_for(
                client.post(
                    "/api/sources/oscam-test/checkout"
                ),
                timeout=5,
            )

    response = asyncio.run(request_without_runtime())

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Managed runtime required.",
        "code": "runtime_not_bound",
    }
    assert calls == []

    print("PASS: Unbound runtime rejects checkout")
