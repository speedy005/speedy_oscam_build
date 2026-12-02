"""Offline tests for API task activation."""

from unittest.mock import Mock

import pytest

from app.api.routes import builds
from app.core.build_task_registry import BuildTaskRegistry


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


def test_patch_is_active(registry):
    assert builds._reserve_patch_operation("build")

    assert registry.snapshot().active == ("build",)
    assert not registry.snapshot().reserved

    builds._release_patch_operation("build")

    assert registry.snapshot().remaining == 0


def test_build_is_initially_reserved(registry):
    assert builds._reserve_build_start("build")

    assert registry.snapshot().reserved == ("build",)
    assert not registry.snapshot().active

    builds._release_build_start("build")


def test_background_is_active_during_publication(
    registry, monkeypatch
):
    coordinator = Mock()

    def publish(build_id, binary_name):
        assert registry.snapshot().active == ("build",)
        assert not registry.snapshot().reserved

    coordinator.execute_and_publish.side_effect = publish

    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )

    assert builds._reserve_build_start("build")
    token = builds._background_task_token("build")

    builds._execute_background_build(
        "build", "oscam", task_token=token
    )

    coordinator.execute_and_publish.assert_called_once()
    assert registry.snapshot().remaining == 0


def test_late_background_task_is_rejected(
    registry, monkeypatch
):
    coordinator = Mock()
    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )

    assert builds._reserve_build_start("build")
    token = builds._background_task_token("build")

    registry.close_admission()

    builds._execute_background_build(
        "build", "oscam", task_token=token
    )

    coordinator.execute_and_publish.assert_not_called()
    assert registry.wait_until_idle(0) == 0
    assert "build" not in builds._pending_starts


def test_stale_token_cannot_take_new_reservation(
    registry, monkeypatch
):
    coordinator = Mock()
    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )

    assert builds._reserve_build_start("build")
    stale = builds._background_task_token("build")

    builds._release_build_start("build")

    assert builds._reserve_build_start("build")
    current = builds._background_task_token("build")

    assert stale is not current

    builds._execute_background_build(
        "build", "oscam", task_token=stale
    )

    coordinator.execute_and_publish.assert_not_called()
    assert registry.snapshot().reserved == ("build",)

    builds._execute_background_build(
        "build", "oscam", task_token=current
    )

    coordinator.execute_and_publish.assert_called_once()
    assert registry.snapshot().remaining == 0


def test_duplicate_activation_is_rejected(registry):
    assert builds._reserve_build_start("build")
    token = builds._background_task_token("build")

    assert builds._activate_background_task("build", token)
    assert not builds._activate_background_task("build", token)

    assert registry.snapshot().active == ("build",)

    builds._release_build_start("build")


def test_unreserved_background_task_is_rejected(
    registry, monkeypatch
):
    coordinator = Mock()
    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )

    builds._execute_background_build(
        "build", "oscam", task_token=object()
    )

    coordinator.execute_and_publish.assert_not_called()
    assert registry.snapshot().remaining == 0


def test_preparation_is_active(registry):
    assert builds._reserve_build_start("build")
    assert builds._activate_preparation_task("build")

    assert registry.snapshot().active == ("build",)

    builds._release_build_start("build")


def test_preparation_rejected_after_close(registry):
    assert builds._reserve_build_start("build")

    registry.close_admission()

    assert not builds._activate_preparation_task("build")

    builds._release_build_start("build")

    assert registry.wait_until_idle(0) == 0


def test_active_task_blocks_shutdown(registry):
    assert builds._reserve_patch_operation("build")

    registry.close_admission()

    assert registry.wait_until_idle(0) == 1

    builds._release_patch_operation("build")

    assert registry.wait_until_idle(0) == 0


def test_qemu_option_preserved(registry, monkeypatch):
    coordinator = Mock()
    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )

    assert builds._reserve_build_start("build")
    token = builds._background_task_token("build")

    builds._execute_background_build(
        "build", "oscam", True, task_token=token
    )

    coordinator.execute_and_publish.assert_called_once_with(
        "build", "oscam", qemu_diagnostics=True
    )

    assert registry.snapshot().remaining == 0


# Mandatory token validation in protected mode.

@pytest.mark.parametrize("token", [None, object()])
def test_invalid_token_cannot_start_build(
    registry, monkeypatch, token
):
    coordinator = Mock()
    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )

    assert builds._reserve_build_start("build")

    builds._execute_background_build(
        "build", "oscam", task_token=token
    )

    coordinator.execute_and_publish.assert_not_called()

    assert registry.snapshot().reserved == ("build",)
    assert not registry.snapshot().active

    builds._release_build_start("build")


@pytest.mark.parametrize("token", [None, object()])
def test_invalid_token_cannot_release_during_shutdown(
    registry, monkeypatch, token
):
    coordinator = Mock()
    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )

    assert builds._reserve_build_start("build")

    valid = builds._background_task_token("build")

    registry.close_admission()

    builds._execute_background_build(
        "build", "oscam", task_token=token
    )

    coordinator.execute_and_publish.assert_not_called()
    assert registry.wait_until_idle(0) == 1

    builds._execute_background_build(
        "build", "oscam", task_token=valid
    )

    coordinator.execute_and_publish.assert_not_called()
    assert registry.wait_until_idle(0) == 0


def test_missing_token_cannot_activate(registry):
    assert builds._reserve_build_start("build")

    assert not builds._activate_background_task(
        "build", None
    )

    assert registry.snapshot().reserved == ("build",)

    builds._release_build_start("build")


def test_completed_token_cannot_be_reused(
    registry, monkeypatch
):
    coordinator = Mock()
    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )

    assert builds._reserve_build_start("build")

    token = builds._background_task_token("build")

    builds._execute_background_build(
        "build", "oscam", task_token=token
    )

    builds._execute_background_build(
        "build", "oscam", task_token=token
    )

    coordinator.execute_and_publish.assert_called_once()
    assert registry.snapshot().remaining == 0


def test_legacy_callback_without_token(
    registry, monkeypatch
):
    builds.bind_task_registry(None)

    coordinator = Mock()
    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )

    assert builds._reserve_build_start("build")

    builds._execute_background_build("build", "oscam")

    coordinator.execute_and_publish.assert_called_once()
    assert "build" not in builds._pending_starts


def test_protected_token_rejected_in_legacy_mode(
    registry, monkeypatch
):
    assert builds._reserve_build_start("build")

    stale = builds._background_task_token("build")

    builds._release_build_start("build")
    builds.bind_task_registry(None)

    coordinator = Mock()
    monkeypatch.setattr(
        builds, "coordinator", coordinator
    )

    assert builds._reserve_build_start("build")

    builds._execute_background_build(
        "build", "oscam", task_token=stale
    )

    coordinator.execute_and_publish.assert_not_called()
    assert "build" in builds._pending_starts

    builds._release_build_start("build")
