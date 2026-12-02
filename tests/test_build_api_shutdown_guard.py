"""Offline ASGI shutdown admission tests."""

import asyncio
from unittest.mock import Mock

import pytest

from app.core.api_shutdown_guard import APIShutdownGuard
from app.core.build_task_registry import BuildTaskRegistry


def invoke(guard, *, method="GET", scope_type="http"):
    messages = []

    async def receive():
        return {
            "type": "http.request",
            "body": b"",
            "more_body": False,
        }

    async def send(message):
        messages.append(message)

    scope = {
        "type": scope_type,
        "method": method,
        "path": "/api/backend",
        "headers": [],
    }

    asyncio.run(guard(scope, receive, send))

    return messages


@pytest.fixture
def registry():
    return BuildTaskRegistry()


def make_guard(registry, app):
    return APIShutdownGuard(
        app,
        registry_provider=lambda: registry,
    )


@pytest.mark.parametrize(
    "method",
    ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
)
def test_request_tracked(registry, method):
    called = []

    async def app(scope, receive, send):
        snapshot = registry.snapshot()

        assert snapshot.remaining == 1
        assert not snapshot.reserved
        assert snapshot.active[0].startswith("request:")

        called.append(scope["method"])

        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [],
        })

        await send({
            "type": "http.response.body",
            "body": b"OK",
        })

    messages = invoke(
        make_guard(registry, app),
        method=method,
    )

    assert called == [method]
    assert messages[0]["status"] == 200
    assert registry.snapshot().remaining == 0


@pytest.mark.parametrize(
    "method",
    ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
)
def test_closed_registry_rejects_request(registry, method):
    app = Mock()

    registry.close_admission()

    messages = invoke(
        make_guard(registry, app),
        method=method,
    )

    app.assert_not_called()

    assert messages[0]["status"] == 503
    assert b"runtime_shutting_down" in messages[1]["body"]
    assert registry.wait_until_idle(0) == 0


def test_response_body_remains_tracked(registry):
    async def app(scope, receive, send):
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [],
        })

        assert registry.snapshot().remaining == 1

        await send({
            "type": "http.response.body",
            "body": b"first",
            "more_body": True,
        })

        assert registry.snapshot().remaining == 1

        await send({
            "type": "http.response.body",
            "body": b"last",
            "more_body": False,
        })

    invoke(make_guard(registry, app))

    assert registry.snapshot().remaining == 0


def test_background_work_remains_tracked(registry):
    async def app(scope, receive, send):
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [],
        })

        await send({
            "type": "http.response.body",
            "body": b"accepted",
        })

        registry.close_admission()

        assert registry.wait_until_idle(0) == 1

        await asyncio.sleep(0)

        assert registry.wait_until_idle(0) == 1

    invoke(make_guard(registry, app))

    assert registry.wait_until_idle(0) == 0


def test_application_error_releases_request(registry):
    async def app(scope, receive, send):
        raise RuntimeError("simulated application failure")

    with pytest.raises(RuntimeError):
        invoke(make_guard(registry, app))

    assert registry.snapshot().remaining == 0


def test_cancelled_request_preserves_tracking(registry):
    async def app(scope, receive, send):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        invoke(make_guard(registry, app))

    snapshot = registry.snapshot()

    assert snapshot.accepting is False
    assert snapshot.remaining == 1
    assert len(snapshot.active) == 1
    assert snapshot.reserved == ()
    assert registry.wait_until_idle(0) == 1


def test_shutdown_between_reserve_and_activate(
    registry, monkeypatch
):
    reserve = registry.reserve

    def reserve_then_close(task_id):
        token = reserve(task_id)
        registry.close_admission()
        return token

    monkeypatch.setattr(
        registry, "reserve", reserve_then_close
    )

    app = Mock()

    messages = invoke(make_guard(registry, app))

    app.assert_not_called()
    assert messages[0]["status"] == 503
    assert registry.wait_until_idle(0) == 0


def test_request_and_build_use_same_registry(registry):
    build_token = registry.reserve("build")
    registry.activate("build", build_token)

    async def app(scope, receive, send):
        snapshot = registry.snapshot()

        assert snapshot.remaining == 2
        assert "build" in snapshot.active

    invoke(make_guard(registry, app))

    assert registry.snapshot().active == ("build",)

    registry.finish("build", build_token)


def test_lifespan_passes_through(registry):
    called = []

    async def app(scope, receive, send):
        called.append(scope["type"])

    registry.close_admission()

    invoke(
        make_guard(registry, app),
        scope_type="lifespan",
    )

    assert called == ["lifespan"]


def test_websocket_is_tracked(registry):
    async def app(scope, receive, send):
        assert registry.snapshot().remaining == 1

    invoke(
        make_guard(registry, app),
        scope_type="websocket",
    )

    assert registry.snapshot().remaining == 0


def test_closed_websocket_is_rejected(registry):
    registry.close_admission()

    app = Mock()

    messages = invoke(
        make_guard(registry, app),
        scope_type="websocket",
    )

    app.assert_not_called()

    assert messages == [{
        "type": "websocket.close",
        "code": 1013,
    }]


def test_legacy_mode_passes_through():
    called = []

    async def app(scope, receive, send):
        called.append(True)

    invoke(make_guard(None, app))

    assert called == [True]


def test_real_application_middleware(monkeypatch, registry):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.api.routes import builds

    monkeypatch.setattr(
        builds, "_task_registry", registry
    )

    client = TestClient(app)

    response = client.get("/api/health")

    assert response.status_code == 200
    assert registry.snapshot().remaining == 0

    registry.close_admission()

    response = client.get("/api/health")

    assert response.status_code == 503
    assert response.json()["code"] == "runtime_shutting_down"


def test_static_requests_also_blocked(monkeypatch, registry):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.api.routes import builds

    monkeypatch.setattr(
        builds, "_task_registry", registry
    )

    registry.close_admission()

    client = TestClient(app)

    assert client.get("/").status_code == 503
    assert client.get("/static/index.html").status_code == 503



@pytest.mark.parametrize(
    "method",
    ["GET", "POST", "PUT", "PATCH", "DELETE"],
)
def test_cancelled_request_blocks_new_requests(
    registry, method
):
    async def cancelled(scope, receive, send):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        invoke(
            make_guard(registry, cancelled),
            method=method,
        )

    downstream = Mock()

    messages = invoke(
        make_guard(registry, downstream),
        method=method,
    )

    downstream.assert_not_called()

    assert messages[0]["status"] == 503
    assert registry.wait_until_idle(0) == 1


def test_cancelled_websocket_preserves_tracking(
    registry
):
    async def cancelled(scope, receive, send):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        invoke(
            make_guard(registry, cancelled),
            scope_type="websocket",
        )

    assert registry.snapshot().accepting is False
    assert registry.wait_until_idle(0) == 1


@pytest.mark.parametrize(
    "error_type",
    [KeyboardInterrupt, SystemExit, GeneratorExit],
)
def test_forced_abort_preserves_tracking(
    registry, error_type
):
    async def aborted(scope, receive, send):
        raise error_type("simulated forced abort")

    with pytest.raises(error_type):
        invoke(make_guard(registry, aborted))

    assert registry.snapshot().accepting is False
    assert registry.wait_until_idle(0) == 1


def test_cancelled_after_response_preserves_tracking(
    registry
):
    async def app(scope, receive, send):
        await send({
            "type": "http.response.start",
            "status": 202,
            "headers": [],
        })

        await send({
            "type": "http.response.body",
            "body": b"accepted",
        })

        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        invoke(make_guard(registry, app))

    assert registry.wait_until_idle(0) == 1


def test_cancellation_preserves_other_active_tasks(
    registry
):
    token = registry.reserve("existing-build")
    registry.activate("existing-build", token)

    async def app(scope, receive, send):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        invoke(make_guard(registry, app))

    assert registry.wait_until_idle(0) == 2

    registry.finish("existing-build", token)

    assert registry.wait_until_idle(0) == 1


def test_cancellation_blocks_reserved_task_activation(
    registry
):
    from app.core.build_task_registry import BuildTaskError

    token = registry.reserve("queued-build")

    async def app(scope, receive, send):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        invoke(make_guard(registry, app))

    with pytest.raises(BuildTaskError):
        registry.activate("queued-build", token)

    registry.abandon("queued-build", token)

    assert registry.wait_until_idle(0) == 1


def test_cancellation_blocks_runtime_shutdown(
    registry
):
    from app.core.build_runtime import shutdown_runtime_tasks

    async def app(scope, receive, send):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        invoke(make_guard(registry, app))

    runner = Mock()
    runner.shutdown.return_value = 0

    with pytest.raises(
        RuntimeError,
        match="Build task shutdown incomplete",
    ):
        shutdown_runtime_tasks(
            runner,
            registry,
            timeout_seconds=0,
        )

    runner.shutdown.assert_called_once()

    assert registry.wait_until_idle(0) == 1


def test_actual_asyncio_task_cancellation(registry):
    async def scenario():
        started = asyncio.Event()
        blocked = asyncio.Event()

        async def app(scope, receive, send):
            started.set()
            await blocked.wait()

        guard = make_guard(registry, app)

        task = asyncio.create_task(
            guard(
                {"type": "http"},
                Mock(),
                Mock(),
            )
        )

        await asyncio.wait_for(
            started.wait(), timeout=2
        )

        assert registry.snapshot().remaining == 1

        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert registry.snapshot().accepting is False
        assert registry.wait_until_idle(0) == 1

    asyncio.run(scenario())
