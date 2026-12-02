"""Offline lifecycle tests for complete build tasks."""

from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from app.core.build_task_registry import (
    BuildTaskRegistry,
    BuildTaskError,
)


def test_initial_registry():
    registry = BuildTaskRegistry()
    snapshot = registry.snapshot()

    assert snapshot.accepting is True
    assert snapshot.remaining == 0


def test_reserved_task_is_counted():
    registry = BuildTaskRegistry()
    registry.reserve("build")

    assert registry.snapshot().reserved == ("build",)
    assert registry.snapshot().remaining == 1


def test_active_task_is_counted():
    registry = BuildTaskRegistry()
    token = registry.reserve("build")
    registry.activate("build", token)

    assert registry.snapshot().reserved == ()
    assert registry.snapshot().active == ("build",)
    assert registry.snapshot().remaining == 1


def test_complete_task():
    registry = BuildTaskRegistry()
    token = registry.reserve("build")
    registry.activate("build", token)
    registry.finish("build", token)

    assert registry.snapshot().remaining == 0


def test_abandon_queued_task():
    registry = BuildTaskRegistry()
    token = registry.reserve("build")
    registry.abandon("build", token)

    assert registry.snapshot().remaining == 0


@pytest.mark.parametrize("active", [False, True])
def test_duplicate_reservation(active):
    registry = BuildTaskRegistry()
    token = registry.reserve("build")

    if active:
        registry.activate("build", token)

    with pytest.raises(BuildTaskError):
        registry.reserve("build")


@pytest.mark.parametrize(
    "build_id", [None, True, 123, "", "a" * 129]
)
def test_invalid_task_id(build_id):
    registry = BuildTaskRegistry()

    with pytest.raises(ValueError):
        registry.reserve(build_id)


def test_close_rejects_new_tasks():
    registry = BuildTaskRegistry()
    registry.close_admission()

    with pytest.raises(BuildTaskError):
        registry.reserve("build")


def test_close_rejects_queued_activation():
    registry = BuildTaskRegistry()
    token = registry.reserve("build")
    registry.close_admission()

    with pytest.raises(BuildTaskError):
        registry.activate("build", token)

    assert registry.snapshot().remaining == 1

    registry.abandon("build", token)
    assert registry.wait_until_idle(0) == 0


def test_active_task_can_finish_after_close():
    registry = BuildTaskRegistry()
    token = registry.reserve("build")
    registry.activate("build", token)
    registry.close_admission()

    assert registry.wait_until_idle(0) == 1

    registry.finish("build", token)
    assert registry.wait_until_idle(0) == 0


def test_reserved_task_prevents_idle():
    registry = BuildTaskRegistry()
    registry.reserve("build")
    registry.close_admission()

    assert registry.wait_until_idle(0) == 1


def test_wait_requires_closed_admission():
    registry = BuildTaskRegistry()

    with pytest.raises(BuildTaskError):
        registry.wait_until_idle(0)


@pytest.mark.parametrize(
    "timeout",
    [None, True, -1, 61, float("nan"), float("inf"), "1"]
)
def test_invalid_timeout(timeout):
    registry = BuildTaskRegistry()
    registry.close_admission()

    with pytest.raises(ValueError):
        registry.wait_until_idle(timeout)


@pytest.mark.parametrize(
    "operation", ["activate", "abandon", "finish"]
)
def test_unknown_task(operation):
    registry = BuildTaskRegistry()

    with pytest.raises(BuildTaskError):
        getattr(registry, operation)("missing", object())


@pytest.mark.parametrize(
    "operation", ["activate", "abandon", "finish"]
)
def test_wrong_token(operation):
    registry = BuildTaskRegistry()
    token = registry.reserve("build")

    if operation == "finish":
        registry.activate("build", token)

    with pytest.raises(BuildTaskError):
        getattr(registry, operation)("build", object())

    assert registry.snapshot().remaining == 1


def test_stale_token_cannot_release_new_task():
    registry = BuildTaskRegistry()
    old = registry.reserve("build")
    registry.abandon("build", old)

    new = registry.reserve("build")

    with pytest.raises(BuildTaskError):
        registry.abandon("build", old)

    registry.abandon("build", new)


def test_active_task_cannot_be_abandoned():
    registry = BuildTaskRegistry()
    token = registry.reserve("build")
    registry.activate("build", token)

    with pytest.raises(BuildTaskError):
        registry.abandon("build", token)


def test_reserved_task_cannot_be_finished():
    registry = BuildTaskRegistry()
    token = registry.reserve("build")

    with pytest.raises(BuildTaskError):
        registry.finish("build", token)


def test_multiple_tasks():
    registry = BuildTaskRegistry()
    first = registry.reserve("first")
    second = registry.reserve("second")

    registry.activate("first", first)
    registry.close_admission()

    assert registry.wait_until_idle(0) == 2

    registry.finish("first", first)
    assert registry.wait_until_idle(0) == 1

    registry.abandon("second", second)
    assert registry.wait_until_idle(0) == 0


def test_concurrent_duplicate_reservations():
    registry = BuildTaskRegistry()
    barrier = threading.Barrier(2, timeout=2)

    def reserve():
        barrier.wait()

        try:
            registry.reserve("build")
            return True
        except BuildTaskError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(reserve)
        second = pool.submit(reserve)

        results = [
            first.result(timeout=3),
            second.result(timeout=3),
        ]

    assert sorted(results) == [False, True]
    assert registry.snapshot().remaining == 1


def test_close_is_idempotent():
    registry = BuildTaskRegistry()
    registry.close_admission()
    registry.close_admission()

    assert registry.snapshot().accepting is False
    assert registry.wait_until_idle(0) == 0
