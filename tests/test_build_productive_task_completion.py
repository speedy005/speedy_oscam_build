
"""Protected API task completion and admission tests."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, RLock
from unittest.mock import Mock

import pytest

from fastapi import BackgroundTasks, HTTPException

from app.api.routes import builds
from app.core.build_runtime import BuildRuntime
from app.core.build_task_registry import BuildTaskRegistry


BUILD_ID = "a" * 32
OTHER_ID = "b" * 32


@pytest.fixture
def runtime(monkeypatch):
    monitor = Mock()
    monitor.get_session.return_value = {
        "status": "running",
        "workspace_path": "/synthetic/workspace",
    }

    runner = Mock()
    runner._lock = RLock()
    runner._shutting_down = False
    runner._signal_failures = {}
    runner._unresolved_children = {}

    def remember_failure(build_id, exc):
        with runner._lock:
            runner._signal_failures[build_id] = str(exc)

    runner._remember_signal_failure.side_effect = (
        remember_failure
    )

    coordinator = Mock()
    coordinator.runner = runner
    coordinator.preflight.return_value.ready = True
    coordinator.binary_name.return_value = "oscam-test"

    monkeypatch.setattr(builds, "_bound_runtime", None)
    monkeypatch.setattr(builds, "_task_registry", None)
    monkeypatch.setattr(builds, "monitor", None)
    monkeypatch.setattr(builds, "coordinator", None)
    monkeypatch.setattr(builds, "runner", None)
    monkeypatch.setattr(builds, "_pending_starts", set())
    monkeypatch.setattr(
        builds, "_pending_patch_operations", set()
    )
    monkeypatch.setattr(builds, "_task_tokens", {})
    monkeypatch.setattr(
        builds, "_active_registry_tasks", set()
    )
    monkeypatch.setattr(
        builds, "require_build_recovery_clear", Mock()
    )

    runtime = BuildRuntime(
        monitor=monitor,
        coordinator=coordinator,
        runner=runner,
        tasks=BuildTaskRegistry(),
    )

    builds.bind_runtime(runtime)

    yield runtime


def reserve(build_id=BUILD_ID):
    assert builds._reserve_build_start(
        build_id, exclusive=True
    )

    token = builds._background_task_token(build_id)
    assert token is not None
    return token


def execute(token, *, qemu=False, build_id=BUILD_ID):
    builds._execute_background_build(
        build_id,
        "oscam-test",
        qemu,
        task_token=token,
    )


def assert_idle(runtime):
    assert runtime.tasks.snapshot().remaining == 0
    assert not builds._pending_starts
    assert not builds._task_tokens
    assert not builds._active_registry_tasks


@pytest.mark.parametrize("qemu", [False, True])
def test_release_after_complete_publication(runtime, qemu):
    events = []

    def publish(*args, **kwargs):
        assert runtime.tasks.snapshot().active == (BUILD_ID,)
        assert BUILD_ID in builds._pending_starts
        events.append("publication")

    def release(build_id):
        assert build_id == BUILD_ID
        assert runtime.tasks.snapshot().active == (BUILD_ID,)
        assert BUILD_ID in builds._pending_starts
        events.append("journal")

    runtime.coordinator.execute_and_publish.side_effect = (
        publish
    )
    runtime.runner.release_completed_task.side_effect = release

    execute(reserve(), qemu=qemu)

    assert events == ["publication", "journal"]

    kwargs = {"qemu_diagnostics": True} if qemu else {}

    runtime.coordinator.execute_and_publish.assert_called_once_with(
        BUILD_ID, "oscam-test", **kwargs
    )

    assert_idle(runtime)


@pytest.mark.parametrize("status", ["success", "failed", "cancelled"])
def test_terminal_build_releases_task(runtime, status):
    runtime.coordinator.execute_and_publish.return_value = {
        "status": status
    }

    execute(reserve())

    runtime.runner.release_completed_task.assert_called_once_with(
        BUILD_ID
    )

    assert_idle(runtime)


def test_publication_exception_preserves_journal(runtime):
    runtime.coordinator.execute_and_publish.side_effect = (
        RuntimeError("Publication failed")
    )

    execute(reserve())

    runtime.runner.release_completed_task.assert_not_called()
    runtime.monitor.finish.assert_called_once()

    assert_idle(runtime)


@pytest.mark.parametrize("status", ["running", "success", "failed"])
def test_archive_failure_requires_recovery(runtime, status):
    runtime.monitor.get_session.return_value["status"] = status

    runtime.runner.release_completed_task.side_effect = (
        OSError("Archive failed")
    )

    execute(reserve())

    assert BUILD_ID in runtime.runner._signal_failures

    with pytest.raises(HTTPException) as error:
        builds.builds_start(
            OTHER_ID, BackgroundTasks()
        )

    assert error.value.status_code == 503
    assert_idle(runtime)


def test_archive_failure_logged(runtime, caplog):
    runtime.runner.release_completed_task.side_effect = (
        OSError("Archive failed")
    )

    execute(reserve())

    assert "Journal release failed" in caplog.text
    assert "process recovery required" in caplog.text


@pytest.mark.parametrize("phase", ["publication", "journal"])
def test_parallel_start_blocked_until_task_end(runtime, phase):
    def competing_start(*args, **kwargs):
        with pytest.raises(HTTPException) as error:
            builds.builds_start(
                OTHER_ID, BackgroundTasks()
            )

        assert error.value.status_code == 409
        assert runtime.tasks.snapshot().active == (BUILD_ID,)

    if phase == "publication":
        runtime.coordinator.execute_and_publish.side_effect = (
            competing_start
        )
    else:
        runtime.runner.release_completed_task.side_effect = (
            competing_start
        )

    execute(reserve())

    assert_idle(runtime)


@pytest.mark.parametrize("workers", [2, 4, 8, 16])
def test_concurrent_exclusive_reservation(runtime, workers):
    barrier = Barrier(workers)

    def attempt(index):
        build_id = f"{index + 1:032x}"
        barrier.wait(timeout=5)

        return (
            build_id,
            builds._reserve_build_start(
                build_id, exclusive=True
            ),
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(attempt, range(workers)))

    accepted = [
        build_id
        for build_id, result in results
        if result
    ]

    assert len(accepted) == 1
    assert runtime.tasks.snapshot().reserved == tuple(accepted)

    builds._release_build_start(accepted[0])

    assert_idle(runtime)


def test_wrong_background_token_cannot_release(runtime):
    token = reserve()

    execute(object())

    runtime.coordinator.execute_and_publish.assert_not_called()
    runtime.runner.release_completed_task.assert_not_called()

    assert runtime.tasks.snapshot().reserved == (BUILD_ID,)

    execute(token)

    assert_idle(runtime)


def test_duplicate_background_execution_refused(runtime):
    token = reserve()

    execute(token)
    execute(token)

    runtime.coordinator.execute_and_publish.assert_called_once()
    runtime.runner.release_completed_task.assert_called_once()

    assert_idle(runtime)


def test_shutdown_before_activation(runtime):
    token = reserve()
    runtime.tasks.close_admission()

    execute(token)

    runtime.coordinator.execute_and_publish.assert_not_called()
    runtime.runner.release_completed_task.assert_not_called()

    assert_idle(runtime)


def test_shutdown_during_publication(runtime):
    def publish(*args, **kwargs):
        runtime.tasks.close_admission()
        runtime.runner._shutting_down = True

    runtime.coordinator.execute_and_publish.side_effect = publish

    execute(reserve())

    runtime.runner.release_completed_task.assert_called_once_with(
        BUILD_ID
    )

    assert not runtime.tasks.snapshot().accepting
    assert_idle(runtime)


@pytest.mark.parametrize("count", [2, 3, 5])
def test_repeated_api_tasks(runtime, count):
    for index in range(count):
        build_id = f"{index + 1:032x}"

        background = BackgroundTasks()

        result = builds.builds_start(
            build_id, background
        )

        assert result["start_accepted"] is True
        assert len(background.tasks) == 1

        task = background.tasks[0]
        task.func(*task.args, **task.kwargs)

        assert_idle(runtime)

    assert runtime.coordinator.execute_and_publish.call_count == count
    assert runtime.runner.release_completed_task.call_count == count
