"""Offline tests for API task registry binding."""

from unittest.mock import Mock

import pytest

from app.api.routes import builds
from app.core.build_task_registry import (
    BuildTaskRegistry,
    BuildTaskError,
)


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(builds, "_pending_starts", set())
    monkeypatch.setattr(
        builds, "_pending_patch_operations", set()
    )
    monkeypatch.setattr(builds, "_task_tokens", {})
    monkeypatch.setattr(
        builds, "_active_registry_tasks", set()
    )
    monkeypatch.setattr(builds, "_task_registry", None)

    registry = BuildTaskRegistry()
    builds.bind_task_registry(registry)

    return registry


@pytest.mark.parametrize(
    "kind", ["build_start", "patch_operation"]
)
def test_reservation_is_tracked(registry, kind):
    reserve = getattr(builds, "_reserve_" + kind)
    release = getattr(builds, "_release_" + kind)

    assert reserve("build")
    if kind == "patch_operation":
        assert registry.snapshot().active == ("build",)
    else:
        assert registry.snapshot().reserved == ("build",)

    release("build")

    assert registry.snapshot().remaining == 0


@pytest.mark.parametrize(
    "kind", ["build_start", "patch_operation"]
)
def test_closed_registry_rejects_reservation(
    registry, kind
):
    registry.close_admission()

    reserve = getattr(builds, "_reserve_" + kind)

    assert not reserve("build")
    assert not builds._pending_starts
    assert not builds._pending_patch_operations
    assert registry.snapshot().remaining == 0


def test_duplicate_operations_are_rejected(registry):
    assert builds._reserve_build_start("build")
    assert not builds._reserve_build_start("build")
    assert not builds._reserve_patch_operation("build")

    assert registry.snapshot().remaining == 1

    builds._release_build_start("build")


def test_patch_blocks_build_start(registry):
    assert builds._reserve_patch_operation("build")
    assert not builds._reserve_build_start("build")

    builds._release_patch_operation("build")

    assert registry.snapshot().remaining == 0


def test_wrong_operation_cannot_release_task(registry):
    assert builds._reserve_build_start("build")

    builds._release_patch_operation("build")

    assert registry.snapshot().remaining == 1

    builds._release_build_start("build")


def test_duplicate_release_is_harmless(registry):
    assert builds._reserve_build_start("build")

    builds._release_build_start("build")
    builds._release_build_start("build")

    assert registry.snapshot().remaining == 0


def test_multiple_builds(registry):
    assert builds._reserve_build_start("first")
    assert builds._reserve_patch_operation("second")

    assert registry.snapshot().remaining == 2

    builds._release_build_start("first")
    builds._release_patch_operation("second")

    assert registry.snapshot().remaining == 0


def test_rebinding_while_busy_is_rejected(registry):
    assert builds._reserve_build_start("build")

    with pytest.raises(BuildTaskError):
        builds.bind_task_registry(BuildTaskRegistry())

    assert builds._task_registry is registry

    builds._release_build_start("build")


def test_unbinding_while_busy_is_rejected(registry):
    assert builds._reserve_patch_operation("build")

    with pytest.raises(BuildTaskError):
        builds.bind_task_registry(None)

    builds._release_patch_operation("build")


def test_idle_registry_can_be_replaced(registry):
    replacement = BuildTaskRegistry()
    builds.bind_task_registry(replacement)

    assert builds._task_registry is replacement
    assert builds._reserve_build_start("build")

    assert registry.snapshot().remaining == 0
    assert replacement.snapshot().remaining == 1

    builds._release_build_start("build")


def test_closed_registry_cannot_be_bound(registry):
    replacement = BuildTaskRegistry()
    replacement.close_admission()

    with pytest.raises(BuildTaskError):
        builds.bind_task_registry(replacement)


def test_busy_registry_cannot_be_bound(registry):
    replacement = BuildTaskRegistry()
    replacement.reserve("external")

    with pytest.raises(BuildTaskError):
        builds.bind_task_registry(replacement)


def test_invalid_registry_is_rejected(registry):
    with pytest.raises(TypeError):
        builds.bind_task_registry(object())


def test_release_after_admission_closed(registry):
    assert builds._reserve_build_start("build")
    registry.close_admission()

    assert registry.wait_until_idle(0) == 1

    builds._release_build_start("build")

    assert registry.wait_until_idle(0) == 0


def test_background_publication_remains_tracked(
    registry, monkeypatch
):
    coordinator = Mock()

    def publish(build_id, binary_name):
        assert registry.snapshot().remaining == 1
        assert build_id in builds._pending_starts

    coordinator.execute_and_publish.side_effect = publish

    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )

    assert builds._reserve_build_start("build")

    token = builds._background_task_token("build")

    builds._execute_background_build(
        "build", "oscam", task_token=token
    )

    coordinator.execute_and_publish.assert_called_once_with(
        "build", "oscam"
    )

    assert registry.snapshot().remaining == 0


def test_background_failure_releases_tracking(
    registry, monkeypatch
):
    coordinator = Mock()
    coordinator.execute_and_publish.side_effect = (
        RuntimeError("simulated failure")
    )

    monitor = Mock()
    monitor.get_session.return_value = {
        "status": "running"
    }

    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )
    monkeypatch.setattr(builds, "monitor", monitor)

    assert builds._reserve_build_start("build")

    token = builds._background_task_token("build")

    builds._execute_background_build(
        "build", "oscam", task_token=token
    )

    monitor.finish.assert_called_once()
    assert registry.snapshot().remaining == 0


def test_legacy_mode_remains_available(registry):
    builds.bind_task_registry(None)

    assert builds._reserve_build_start("build")
    assert registry.snapshot().remaining == 0

    builds._release_build_start("build")
