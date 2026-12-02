"""Regression tests for protected explicit Git fetch."""

from contextlib import contextmanager
from types import SimpleNamespace
from threading import Lock

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import builds
from app.api.routes import sources
from app.services.source_manager import operations
from app.services.source_manager import nitro_checkout_runtime as runtime


@pytest.fixture
def api_client():
    app = FastAPI()
    app.include_router(sources.router)
    return TestClient(app)


@pytest.mark.parametrize("bound", [
    None,
    SimpleNamespace(
        runner=SimpleNamespace(
            _supervised=False,
            _process_root=None,
        )
    ),
])
def test_fetch_rejects_unprotected_runtime(
    monkeypatch, api_client, bound
):
    monkeypatch.setattr(
        builds, "get_bound_runtime", lambda: bound
    )

    def forbidden(*args, **kwargs):
        pytest.fail("Unprotected fetch reached operation")

    monkeypatch.setattr(
        sources, "fetch_registered_source", forbidden
    )

    response = api_client.post(
        "/api/sources/test/fetch"
    )

    assert response.status_code == 503


def test_fetch_runtime_forwards_exact_runner(monkeypatch):
    selected_runtime = object()
    command_runner = lambda *a, **k: None
    calls = []

    def admission(
        bound, source_id, *, checkout_operation
    ):
        assert bound is selected_runtime

        return checkout_operation(
            source_id,
            url_precheck=lambda *a, **k: pytest.fail(
                "Unexpected checkout URL precheck"
            ),
            command_runner=command_runner,
        )

    def fetch(source_id, *, command_runner):
        calls.append((source_id, command_runner))
        return {"status": "fetched"}

    monkeypatch.setattr(
        runtime, "checkout_with_runtime", admission
    )

    assert runtime.fetch_with_runtime(
        selected_runtime,
        "test",
        fetch_operation=fetch,
    ) == {"status": "fetched"}

    assert calls == [("test", command_runner)]


def test_fetch_runtime_rejects_missing_runner(monkeypatch):
    def admission(
        bound, source_id, *, checkout_operation
    ):
        return checkout_operation(
            source_id,
            url_precheck=None,
            command_runner=None,
        )

    def forbidden(*args, **kwargs):
        pytest.fail("Missing runner reached fetch")

    monkeypatch.setattr(
        runtime, "checkout_with_runtime", admission
    )

    with pytest.raises(runtime.CheckoutRuntimeUnavailable):
        runtime.fetch_with_runtime(
            object(),
            "test",
            fetch_operation=forbidden,
        )


@pytest.mark.parametrize("failure", [False, True])
def test_fetch_operation_preserves_lock_and_runner(
    monkeypatch, failure
):
    events = []
    lock = Lock()
    runner = lambda *a, **k: None

    source = SimpleNamespace(
        id="test",
        source_type=operations.SourceType.GIT,
    )

    @contextmanager
    def managed_lock():
        assert lock.locked()
        events.append("enter")

        try:
            yield
        finally:
            events.append("exit")

    def get_source(source_id):
        assert source_id == "test"
        assert lock.locked()
        events.append("registry")
        return source

    def fetch(selected, *, command_runner):
        assert selected is source
        assert command_runner is runner
        assert lock.locked()

        events.append("fetch")

        if failure:
            raise operations.SourceCheckoutError(
                "Simulated fetch failure"
            )

        return {"status": "fetched"}

    monkeypatch.setattr(
        operations, "_CHECKOUT_LOCK", lock
    )

    monkeypatch.setattr(
        operations, "managed_checkout_lock", managed_lock
    )

    monkeypatch.setattr(
        operations, "get_source", get_source
    )

    monkeypatch.setattr(
        operations, "fetch_git_remote", fetch
    )

    if failure:
        with pytest.raises(operations.SourceCheckoutError):
            operations.fetch_registered_source(
                "test", command_runner=runner
            )
    else:
        assert operations.fetch_registered_source(
            "test", command_runner=runner
        ) == {"status": "fetched"}

    assert events == [
        "enter", "registry", "fetch", "exit"
    ]

    assert not lock.locked()


@pytest.mark.parametrize("status", [200, 404, 409, 503])
def test_fetch_http_contract(
    monkeypatch, api_client, status
):
    selected_runtime = object()
    command_runner = lambda *a, **k: None
    calls = []

    monkeypatch.setattr(
        builds,
        "get_bound_runtime",
        lambda: selected_runtime,
    )

    def admission(
        bound, source_id, *, checkout_operation
    ):
        assert bound is selected_runtime

        if status == 503:
            raise runtime.CheckoutRuntimeUnavailable(
                "Runtime unavailable"
            )

        return checkout_operation(
            source_id,
            url_precheck=None,
            command_runner=command_runner,
        )

    def fetch(source_id, *, command_runner):
        calls.append(source_id)

        if status == 404:
            raise operations.SourceRegistryError(
                "Unknown source"
            )

        if status == 409:
            raise operations.SourceCheckoutError(
                "Fetch blocked"
            )

        return {
            "source_id": source_id,
            "status": "fetched",
            "checkout_unchanged": True,
        }

    monkeypatch.setattr(
        runtime, "checkout_with_runtime", admission
    )

    monkeypatch.setattr(
        sources, "fetch_registered_source", fetch
    )

    response = api_client.post(
        "/api/sources/test/fetch"
    )

    assert response.status_code == status, response.text

    if status == 200:
        assert response.json() == {
            "source_id": "test",
            "status": "fetched",
            "checkout_unchanged": True,
        }

    assert calls == ([] if status == 503 else ["test"])
