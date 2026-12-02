from unittest.mock import Mock

from fastapi.testclient import TestClient

from app import main


def test_fastapi_shutdown_calls_build_runner(monkeypatch):
    """Normal FastAPI shutdown must cancel active builds."""
    shutdown = Mock(return_value=0)
    monkeypatch.setattr(main.build_routes.runner, "shutdown", shutdown)

    with TestClient(main.app) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

        shutdown.assert_not_called()

    shutdown.assert_called_once_with()


def test_runner_shutdown_waits_for_cleanup(monkeypatch):
    """Shutdown waits until a starting build is removed."""
    import threading
    import time

    from app.services.build_engine.runner import BuildRunner

    runner = BuildRunner(Mock())
    build_id = "simulated-build"

    with runner._lock:
        runner._starting.add(build_id)

    def complete_cleanup():
        time.sleep(0.1)
        with runner._lock:
            runner._starting.discard(build_id)

    worker = threading.Thread(target=complete_cleanup)
    worker.start()

    try:
        remaining = runner.shutdown(timeout_seconds=1.0)
    finally:
        worker.join(timeout=2.0)

    assert remaining == 0


def test_runner_shutdown_reports_timeout(monkeypatch):
    """Shutdown reports builds that remain after the deadline."""
    from app.services.build_engine.runner import BuildRunner

    runner = BuildRunner(Mock())
    build_id = "stuck-build"

    with runner._lock:
        runner._starting.add(build_id)

    remaining = runner.shutdown(timeout_seconds=0.1)

    assert remaining == 1

    with runner._lock:
        runner._starting.clear()
        runner._cancelled.clear()


def test_runner_rejects_new_builds_after_shutdown():
    """A stopped runner must never accept another build."""
    import pytest

    from app.services.build_engine.runner import BuildRunner

    monitor = Mock()
    monitor.get_session.return_value = {"status": "running"}
    runner = BuildRunner(monitor)

    assert runner.shutdown(timeout_seconds=0.1) == 0
    assert runner.shutdown(timeout_seconds=0.1) == 0

    with pytest.raises(ValueError, match="shutting down"):
        runner._run_internal(
            "test-build",
            ["make", "all"],
            "/tmp",
        )

    monitor.set_phase.assert_not_called()


def test_shutdown_cancels_registered_process_group(monkeypatch):
    """Shutdown must send SIGTERM to an active build process group."""
    import signal

    from app.services.build_engine.runner import BuildRunner
    import app.services.build_engine.runner as runner_module

    runner = BuildRunner(Mock())

    process = Mock()
    process.pid = 123456
    process.poll.return_value = None

    signals = []

    monkeypatch.setattr(
        runner_module.os,
        "killpg",
        lambda pid, sig: signals.append((pid, sig)),
    )

    # Avoid starting an escalation thread in this unit test.
    monkeypatch.setattr(
        runner,
        "_schedule_escalation",
        lambda build_id, proc: None,
    )

    with runner._lock:
        runner._processes["test-build"] = process

    remaining = runner.shutdown(timeout_seconds=0.05)

    assert (123456, signal.SIGTERM) in signals
    assert remaining == 1
    assert runner._shutting_down is True
    assert "test-build" in runner._cancelled


def test_shutdown_escalates_to_sigkill(monkeypatch):
    """A non-terminating build group must receive SIGKILL."""
    import signal

    from app.services.build_engine.runner import BuildRunner
    import app.services.build_engine.runner as runner_module

    runner = BuildRunner(Mock())

    process = Mock()
    process.pid = 123456
    process.poll.return_value = None

    signals = []

    monkeypatch.setattr(
        runner_module.os,
        "killpg",
        lambda pid, sig: signals.append((pid, sig)),
    )

    # Avoid real waiting and background threads.
    monkeypatch.setattr(
        runner_module.time,
        "sleep",
        lambda seconds: None,
    )

    monkeypatch.setattr(
        runner,
        "_schedule_escalation",
        lambda build_id, proc: runner._escalate_termination(
            build_id,
            proc,
            grace_seconds=0,
        ),
    )

    with runner._lock:
        runner._processes["test-build"] = process

    remaining = runner.shutdown(timeout_seconds=0.01)

    assert signals == [
        (123456, signal.SIGTERM),
        (123456, signal.SIGKILL),
    ]
    assert remaining == 1


def test_shutdown_cancels_build_during_startup():
    """Shutdown must mark a starting build for cancellation."""
    from app.services.build_engine.runner import BuildRunner

    monitor = Mock()
    runner = BuildRunner(monitor)
    build_id = "starting-build"

    with runner._lock:
        runner._starting.add(build_id)

    remaining = runner.shutdown(timeout_seconds=0.05)

    assert remaining == 1
    assert runner._shutting_down is True

    with runner._lock:
        assert build_id in runner._cancelled
        assert build_id in runner._starting

    monitor.finish.assert_not_called()


def test_shutdown_waits_for_build_metadata_finalization(tmp_path):
    """Shutdown must not finish while monitor.finish() is still running."""
    import sys
    import threading

    from app.services.build_engine.runner import BuildRunner

    build_id = "finalizing-build"
    finishing = threading.Event()
    release_finish = threading.Event()

    monitor = Mock()
    monitor.get_session.return_value = {"status": "running"}

    def finish(*args, **kwargs):
        finishing.set()
        if not release_finish.wait(timeout=5):
            raise TimeoutError("Test did not release monitor.finish")
        return {"status": "success"}

    monitor.finish.side_effect = finish

    runner = BuildRunner(monitor)
    results = []
    errors = []

    def execute():
        try:
            results.append(
                runner.run(
                    build_id,
                    [sys.executable, "-c", "print('done')"],
                    tmp_path,
                )
            )
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=execute)
    worker.start()

    try:
        assert finishing.wait(timeout=5), "Build did not reach monitor.finish"

        with runner._lock:
            assert build_id in runner._starting
            assert build_id not in runner._processes

        remaining = runner.shutdown(timeout_seconds=0.05)
        assert remaining == 1

    finally:
        release_finish.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert not errors, errors
    assert results == [{"status": "success"}]
    assert runner.shutdown(timeout_seconds=0.1) == 0
