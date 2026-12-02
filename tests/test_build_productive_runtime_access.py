"""Offline integration tests for productive runtime access."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app import main
from app.api.routes import builds
from app.core.build_runtime import BuildRuntime
from app.core.build_task_registry import (
    BuildTaskRegistry,
    BuildTaskError,
)


pytestmark = pytest.mark.productive_runtime_access


@pytest.fixture
def runtime(monkeypatch):
    runner = Mock()
    runner.shutdown.return_value = 0

    monitor = Mock()
    coordinator = SimpleNamespace(runner=runner)

    monkeypatch.setattr(builds, "_bound_runtime", None)
    monkeypatch.setattr(builds, "monitor", None)
    monkeypatch.setattr(builds, "coordinator", None)
    monkeypatch.setattr(builds, "runner", None)
    monkeypatch.setattr(builds, "_task_registry", None)

    return BuildRuntime(
        monitor=monitor,
        coordinator=coordinator,
        runner=runner,
        tasks=BuildTaskRegistry(),
    )


@pytest.mark.parametrize(
    "path",
    ["/", "/api/health", "/api/backend", "/docs", "/openapi.json"],
)
def test_unbound_http_access_rejected(runtime, path):
    response = TestClient(main.app).get(path)

    assert response.status_code == 503
    assert response.json()["code"] == "runtime_not_bound"


def test_unbound_startup_rejected(runtime):
    import asyncio

    messages = []

    async def receive():
        return {"type": "lifespan.startup"}

    async def send(message):
        messages.append(message)

    async def check_startup():
        await asyncio.wait_for(
            main.app(
                {
                    "type": "lifespan",
                    "asgi": {
                        "version": "3.0",
                        "spec_version": "2.0",
                    },
                    "state": {},
                },
                receive,
                send,
            ),
            timeout=5.0,
        )

    asyncio.run(check_startup())

    assert len(messages) == 1
    assert messages[0]["type"] == "lifespan.startup.failed"
    assert "Managed runtime required" in messages[0]["message"]
    assert "python -m app" in messages[0]["message"]


def test_bound_health_access(runtime):
    builds.bind_runtime(runtime)

    try:
        response = TestClient(main.app).get("/api/health")

        assert response.status_code == 200
        assert response.json()["status"] == "ok"
    finally:
        runtime.tasks.close_admission()
        builds.unbind_runtime(runtime)


def test_bound_lifespan_closes_admission(runtime):
    builds.bind_runtime(runtime)

    try:
        with TestClient(main.app) as client:
            assert client.get("/api/health").status_code == 200

        assert not runtime.tasks.snapshot().accepting
        runtime.runner.shutdown.assert_not_called()
    finally:
        runtime.tasks.close_admission()
        builds.unbind_runtime(runtime)


def test_access_rejected_after_unbind(runtime):
    builds.bind_runtime(runtime)
    runtime.tasks.close_admission()
    builds.unbind_runtime(runtime)

    response = TestClient(main.app).get("/api/health")

    assert response.status_code == 503
    assert response.json()["code"] == "runtime_not_bound"


@pytest.mark.parametrize("replacement", [None, BuildTaskRegistry()])
def test_bound_registry_cannot_be_replaced(runtime, replacement):
    builds.bind_runtime(runtime)

    try:
        with pytest.raises(BuildTaskError):
            builds.bind_task_registry(replacement)

        assert builds._task_registry is runtime.tasks
    finally:
        runtime.tasks.close_admission()
        builds.unbind_runtime(runtime)


@pytest.mark.parametrize(
    "missing",
    ["monitor", "coordinator", "runner"],
)
def test_incomplete_runtime_rejected(runtime, missing):
    services = {
        "monitor": runtime.monitor,
        "coordinator": runtime.coordinator,
        "runner": runtime.runner,
        "tasks": runtime.tasks,
    }

    services[missing] = None

    with pytest.raises(ValueError):
        builds.bind_runtime(BuildRuntime(**services))

    assert builds.get_bound_runtime() is None
