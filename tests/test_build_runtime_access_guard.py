"""Offline tests for fail-closed runtime access."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app.core.runtime_access_guard import (
    RuntimeAccessGuard,
)


def invoke(guard, scope, incoming=None):
    messages = []

    async def receive():
        return incoming

    async def send(message):
        messages.append(message)

    asyncio.run(
        guard(scope, receive, send)
    )

    return messages


@pytest.mark.parametrize(
    "method",
    ["GET", "POST", "PUT", "PATCH", "DELETE",
     "HEAD", "OPTIONS"],
)
@pytest.mark.parametrize(
    "path",
    ["/", "/api/health", "/api/builds",
     "/static/app.js"],
)
def test_unbound_http_rejected(method, path):
    downstream = AsyncMock()

    guard = RuntimeAccessGuard(
        downstream,
        runtime_provider=lambda: None,
    )

    messages = invoke(
        guard,
        {
            "type": "http",
            "method": method,
            "path": path,
        },
    )

    downstream.assert_not_awaited()

    assert messages[0]["status"] == 503
    assert b"runtime_not_bound" in messages[1]["body"]


def test_unbound_websocket_rejected():
    downstream = AsyncMock()

    guard = RuntimeAccessGuard(
        downstream,
        runtime_provider=lambda: None,
    )

    messages = invoke(
        guard, {"type": "websocket"}
    )

    downstream.assert_not_awaited()

    assert messages == [{
        "type": "websocket.close",
        "code": 1013,
    }]


def test_unbound_lifespan_rejected():
    downstream = AsyncMock()

    guard = RuntimeAccessGuard(
        downstream,
        runtime_provider=lambda: None,
    )

    messages = invoke(
        guard,
        {"type": "lifespan"},
        {"type": "lifespan.startup"},
    )

    downstream.assert_not_awaited()

    assert messages[0]["type"] == (
        "lifespan.startup.failed"
    )

    assert "python -m app" in messages[0]["message"]


@pytest.mark.parametrize(
    "scope_type",
    ["http", "websocket", "lifespan"],
)
def test_bound_runtime_passes_requests(scope_type):
    downstream = AsyncMock()
    runtime = object()

    guard = RuntimeAccessGuard(
        downstream,
        runtime_provider=lambda: runtime,
    )

    scope = {"type": scope_type}

    invoke(guard, scope)

    downstream.assert_awaited_once()

    assert downstream.call_args.args[0] is scope


def test_runtime_binding_checked_per_request():
    downstream = AsyncMock()
    provider = Mock(
        side_effect=[None, object(), None]
    )

    guard = RuntimeAccessGuard(
        downstream,
        runtime_provider=provider,
    )

    scope = {
        "type": "http",
        "method": "GET",
    }

    first = invoke(guard, scope)
    assert first[0]["status"] == 503

    invoke(guard, scope)
    downstream.assert_awaited_once()

    last = invoke(guard, scope)
    assert last[0]["status"] == 503

    assert downstream.await_count == 1
    assert provider.call_count == 3


def test_provider_failure_never_reaches_api():
    downstream = AsyncMock()

    provider = Mock(
        side_effect=RuntimeError(
            "Runtime unavailable"
        )
    )

    guard = RuntimeAccessGuard(
        downstream,
        runtime_provider=provider,
    )

    with pytest.raises(
        RuntimeError,
        match="Runtime unavailable",
    ):
        invoke(guard, {"type": "http"})

    downstream.assert_not_awaited()


def test_unexpected_lifespan_message():
    downstream = AsyncMock()

    guard = RuntimeAccessGuard(
        downstream,
        runtime_provider=lambda: None,
    )

    with pytest.raises(
        RuntimeError,
        match="Unexpected lifespan",
    ):
        invoke(
            guard,
            {"type": "lifespan"},
            {"type": "lifespan.shutdown"},
        )

    downstream.assert_not_awaited()


def test_unknown_scope_rejected():
    downstream = AsyncMock()

    guard = RuntimeAccessGuard(
        downstream,
        runtime_provider=lambda: None,
    )

    with pytest.raises(
        RuntimeError,
        match="Unsupported ASGI scope",
    ):
        invoke(
            guard,
            {"type": "unknown"},
        )

    downstream.assert_not_awaited()
