"""Offline tests for explicit protected runtime binding."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.api.routes import builds
from app.core.build_runtime import BuildRuntime
from app.core.build_task_registry import (
    BuildTaskRegistry,
    BuildTaskError,
)


@pytest.fixture
def runtime(monkeypatch):
    monitor = Mock()
    runner = Mock()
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


def test_initially_unbound(runtime):
    assert builds.get_bound_runtime() is None


def test_bind_all_runtime_services(runtime):
    builds.bind_runtime(runtime)

    assert builds.get_bound_runtime() is runtime
    assert builds.monitor is runtime.monitor
    assert builds.coordinator is runtime.coordinator
    assert builds.runner is runtime.runner
    assert builds._task_registry is runtime.tasks


@pytest.mark.parametrize("invalid", [None, object(), 123, {}])
def test_invalid_runtime_rejected(runtime, invalid):
    with pytest.raises(TypeError):
        builds.bind_runtime(invalid)

    assert builds.get_bound_runtime() is None


def test_duplicate_binding_rejected(runtime):
    builds.bind_runtime(runtime)

    with pytest.raises(BuildTaskError):
        builds.bind_runtime(runtime)

    assert builds.get_bound_runtime() is runtime


def test_inconsistent_runner_rejected(runtime):
    invalid = BuildRuntime(
        monitor=runtime.monitor,
        coordinator=runtime.coordinator,
        runner=Mock(),
        tasks=runtime.tasks,
    )

    with pytest.raises(ValueError):
        builds.bind_runtime(invalid)

    assert builds.get_bound_runtime() is None


def test_invalid_registry_rejected(runtime):
    invalid = BuildRuntime(
        monitor=runtime.monitor,
        coordinator=runtime.coordinator,
        runner=runtime.runner,
        tasks=object(),
    )

    with pytest.raises(TypeError):
        builds.bind_runtime(invalid)


def test_missing_monitor_rejected(runtime):
    invalid = BuildRuntime(
        monitor=None,
        coordinator=runtime.coordinator,
        runner=runtime.runner,
        tasks=runtime.tasks,
    )

    with pytest.raises(ValueError):
        builds.bind_runtime(invalid)


def test_closed_registry_rejected(runtime):
    runtime.tasks.close_admission()

    with pytest.raises(BuildTaskError):
        builds.bind_runtime(runtime)


def test_busy_registry_rejected(runtime):
    token = runtime.tasks.reserve("test-build")

    try:
        with pytest.raises(BuildTaskError):
            builds.bind_runtime(runtime)
    finally:
        runtime.tasks.abandon("test-build", token)


@pytest.mark.parametrize(
    "attribute",
    ["_pending_starts", "_pending_patch_operations"],
)
def test_pending_api_work_blocks_binding(runtime, attribute):
    pending = getattr(builds, attribute)
    pending.add("test-build")

    try:
        with pytest.raises(BuildTaskError):
            builds.bind_runtime(runtime)
    finally:
        pending.clear()


def test_unbind_before_shutdown_rejected(runtime):
    builds.bind_runtime(runtime)

    with pytest.raises(BuildTaskError):
        builds.unbind_runtime(runtime)

    assert builds.get_bound_runtime() is runtime


def test_wrong_runtime_unbind_rejected(runtime):
    builds.bind_runtime(runtime)
    runtime.tasks.close_admission()

    with pytest.raises(BuildTaskError):
        builds.unbind_runtime(object())

    assert builds.get_bound_runtime() is runtime


def test_pending_task_blocks_unbind(runtime):
    builds.bind_runtime(runtime)

    token = runtime.tasks.reserve("test-build")
    runtime.tasks.close_admission()

    try:
        with pytest.raises(BuildTaskError):
            builds.unbind_runtime(runtime)
    finally:
        runtime.tasks.abandon("test-build", token)


def test_controlled_unbind(runtime):
    builds.bind_runtime(runtime)
    runtime.tasks.close_admission()

    builds.unbind_runtime(runtime)

    assert builds.get_bound_runtime() is None
    assert builds.monitor is None
    assert builds.coordinator is None
    assert builds.runner is None
    assert builds._task_registry is None


def test_new_runtime_after_clean_unbind(runtime):
    builds.bind_runtime(runtime)
    runtime.tasks.close_admission()
    builds.unbind_runtime(runtime)

    replacement = BuildRuntime(
        monitor=runtime.monitor,
        coordinator=runtime.coordinator,
        runner=runtime.runner,
        tasks=BuildTaskRegistry(),
    )

    builds.bind_runtime(replacement)

    assert builds.get_bound_runtime() is replacement

    replacement.tasks.close_admission()
    builds.unbind_runtime(replacement)
