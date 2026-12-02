"""Tests for the Python build process runner."""

import sys

import pytest

from app.services.build_engine.monitor import BuildLogMonitor
from app.services.build_engine.runner import BuildRunner


def test_successful_process(tmp_path):
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    session = monitor.create_session("Successful Build")

    result = runner.run(
        session["build_id"],
        [sys.executable, "-c", "print('Build completed')"],
        tmp_path,
    )

    assert result["status"] == "success"
    assert result["phase"] == "COMPLETE"
    assert "Build completed" in monitor.read_log(session["build_id"])
    assert "code 0" in result["last_message"]


def test_failed_process(tmp_path):
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    session = monitor.create_session("Failed Build")

    result = runner.run(
        session["build_id"],
        [sys.executable, "-c", "import sys; sys.exit(7)"],
        tmp_path,
    )

    assert result["status"] == "failed"
    assert "code 7" in result["last_message"]


def test_stderr_is_logged(tmp_path):
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    session = monitor.create_session("Stderr Build")

    result = runner.run(
        session["build_id"],
        [
            sys.executable,
            "-c",
            "import sys; print('warning: test', file=sys.stderr)",
        ],
        tmp_path,
    )

    assert result["status"] == "success"
    assert result["warning_count"] == 1
    assert "warning: test" in monitor.read_log(session["build_id"])


def test_missing_executable(tmp_path):
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    session = monitor.create_session("Missing Executable")

    result = runner.run(
        session["build_id"],
        [str(tmp_path / "nonexistent-build-program")],
        tmp_path,
    )

    assert result["status"] == "failed"
    assert "could not start" in result["last_message"]


@pytest.mark.parametrize(
    "command",
    [[], [""], ["python", ""]],
)
def test_invalid_commands(tmp_path, command):
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    session = monitor.create_session("Invalid Command")

    with pytest.raises(ValueError):
        runner.run(session["build_id"], command, tmp_path)


def test_invalid_working_directory(tmp_path):
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    session = monitor.create_session("Invalid Directory")

    with pytest.raises (ValueError):
        runner.run(
            session["build_id"],
            [sys.executable, "-c", "print('test')"],
            tmp_path / "missing-directory",
        )


def test_cancel_running_process(tmp_path):
    """A running process can be terminated through its build ID."""
    import threading
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    session = monitor.create_session("Cancelled Build")
    build_id = session["build_id"]
    results = {}

    def execute():
        results["session"] = runner.run(
            build_id,
            [
                sys.executable,
                "-u",
                "-c",
                "import time; print('READY', flush=True); time.sleep(30)",
            ],
            tmp_path,
        )

    worker = threading.Thread(target=execute, daemon=True)
    worker.start()

    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if "READY" in monitor.read_log(build_id):
                break
            time.sleep(0.02)
        else:
            pytest.fail("Test process did not become ready within 5 seconds.")

        assert runner.cancel(build_id) is True

        worker.join(timeout=5)
        assert not worker.is_alive(), "Cancelled process did not terminate."
        assert results["session"]["status"] == "cancelled"
        assert runner.cancel(build_id) is False
    finally:
        # Ensure the test process is stopped even if an assertion fails.
        runner.cancel(build_id)
        worker.join(timeout=5)


def test_duplicate_build_start_is_rejected(tmp_path):
    """A second run for the same build ID must not start another process."""
    import threading
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    session = monitor.create_session("Duplicate Start")
    build_id = session["build_id"]
    results = {}
    errors = []

    def execute():
        try:
            results["session"] = runner.run(
                build_id,
                [
                    sys.executable,
                    "-u",
                    "-c",
                    "import time; print('READY', flush=True); time.sleep(30)",
                ],
                tmp_path,
            )
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=execute, daemon=True)
    worker.start()

    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if "READY" in monitor.read_log(build_id):
                break
            time.sleep(0.02)
        else:
            pytest.fail("First process did not become ready.")

        with pytest.raises(ValueError, match="already executing"):
            runner.run(
                build_id,
                [sys.executable, "-c", "print('SECOND_PROCESS')"],
                tmp_path,
            )

        assert "SECOND_PROCESS" not in monitor.read_log(build_id)
        assert runner.cancel(build_id) is True

        worker.join(timeout=5)
        assert not worker.is_alive()
        assert not errors
        assert results["session"]["status"] == "cancelled"
    finally:
        runner.cancel(build_id)
        worker.join(timeout=5)


def test_simultaneous_build_starts(tmp_path):
    """Only one of two simultaneous starts may execute."""
    import threading
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Simultaneous Starts")["build_id"]

    barrier = threading.Barrier(3)
    results = []
    errors = []

    def execute():
        try:
            barrier.wait(timeout=5)
            result = runner.run(
                build_id,
                [
                    sys.executable,
                    "-u",
                    "-c",
                    "import time; print('READY', flush=True); time.sleep(30)",
                ],
                tmp_path,
            )
            results.append(result)
        except Exception as exc:
            errors.append(exc)

    workers = [
        threading.Thread(target=execute, daemon=True)
        for _ in range(2)
    ]

    for worker in workers:
        worker.start()

    try:
        barrier.wait(timeout=5)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if "READY" in monitor.read_log(build_id):
                break
            time.sleep(0.02)
        else:
            pytest.fail("No build process became ready.")

        assert runner.cancel(build_id) is True

        for worker in workers:
            worker.join(timeout=5)

        assert all(not worker.is_alive() for worker in workers)
        assert len(results) == 1
        assert results[0]["status"] == "cancelled"
        assert len(errors) == 1
        assert isinstance(errors[0], ValueError)
        assert "already executing" in str(errors[0])
        assert monitor.read_log(build_id).count("READY") == 1
    finally:
        runner.cancel(build_id)
        for worker in workers:
            worker.join(timeout=5)


def test_cancel_during_process_start(tmp_path, monkeypatch):
    """Cancellation requested during Popen is honored after registration."""
    import subprocess
    import threading
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Cancel During Start")["build_id"]

    real_popen = subprocess.Popen
    entered_start = threading.Event()
    release_start = threading.Event()
    results = {}
    errors = []

    def delayed_popen(*args, **kwargs):
        entered_start.set()
        if not release_start.wait(timeout=5):
            raise RuntimeError("Timed out waiting to release process start.")
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(
        "app.services.build_engine.runner.subprocess.Popen",
        delayed_popen,
    )

    def execute():
        try:
            results["session"] = runner.run(
                build_id,
                [
                    sys.executable,
                    "-u",
                    "-c",
                    "import time; print('READY', flush=True); time.sleep(30)",
                ],
                tmp_path,
            )
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=execute, daemon=True)
    worker.start()

    try:
        assert entered_start.wait(timeout=5), "Runner did not reach Popen."
        assert runner.cancel(build_id) is True

        release_start.set()
        worker.join(timeout=5)

        assert not worker.is_alive(), "Cancelled build did not terminate."
        assert not errors
        assert results["session"]["status"] == "cancelled"
        assert runner.cancel(build_id) is False
    finally:
        release_start.set()
        runner.cancel(build_id)
        worker.join(timeout=5)


def test_cancel_process_ignoring_sigterm(tmp_path):
    """Cancellation must eventually stop a process ignoring SIGTERM."""
    import signal
    import threading
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Ignore SIGTERM")["build_id"]

    results = {}
    errors = []

    def execute():
        try:
            results["session"] = runner.run(
                build_id,
                [
                    sys.executable,
                    "-u",
                    "-c",
                    (
                        "import signal, time; "
                        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                        "print('READY', flush=True); "
                        "time.sleep(30)"
                    ),
                ],
                tmp_path,
            )
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=execute, daemon=True)
    worker.start()

    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if "READY" in monitor.read_log(build_id):
                break
            time.sleep(0.02)
        else:
            raise AssertionError("Test process did not become ready.")

        assert runner.cancel(build_id) is True
        worker.join(timeout=5)

        assert not worker.is_alive(), "SIGTERM-resistant process was not stopped."
        assert not errors
        assert results["session"]["status"] == "cancelled"
    finally:
        runner.cancel(build_id)
        with runner._lock:
            process = runner._processes.get(build_id)
        if process is not None and process.poll() is None:
            import os
            os.killpg(process.pid, signal.SIGKILL)
        worker.join(timeout=5)


def test_cancel_terminates_surviving_child(tmp_path):
    """A child ignoring SIGTERM must not survive cancellation."""
    import os
    import signal
    import subprocess
    import threading
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Surviving Child")["build_id"]

    child_pid_file = tmp_path / "child.pid"
    child_code = (
        "import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('CHILD_READY', flush=True); "
        "time.sleep(30)"
    )
    parent_code = (
        "import subprocess, sys, pathlib; "
        "p = subprocess.Popen([sys.executable, '-u', '-c', sys.argv[2]]); "
        "pathlib.Path(sys.argv[1]).write_text(str(p.pid)); "
        "print('PARENT_READY', flush=True); "
        "p.wait()"
    )

    result = {}
    errors = []

    def execute():
        try:
            result["session"] = runner.run(
                build_id,
                [
                    sys.executable, "-u", "-c",
                    parent_code, str(child_pid_file), child_code,
                ],
                tmp_path,
            )
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=execute, daemon=True)
    worker.start()

    child_pid = None

    try:
        deadline = time.monotonic() + 5

        while time.monotonic() < deadline:
            if (
                child_pid_file.exists()
                and "CHILD_READY" in monitor.read_log(build_id)
            ):
                child_pid = int(child_pid_file.read_text())
                break
            time.sleep(0.02)
        else:
            raise AssertionError("Child process did not become ready.")

        assert runner.cancel(build_id) is True
        worker.join(timeout=5)

        assert not worker.is_alive(), "Build runner did not finish."
        assert not errors
        assert result["session"]["status"] == "cancelled"

        # A zombie is already terminated; only a live child is a failure.
        status_path = tmp_path / "unused"
        proc_status = f"/proc/{child_pid}/status"

        if os.path.exists(proc_status):
            with open(proc_status, encoding="utf-8") as handle:
                status = handle.read()
            assert "State:\tZ" in status, (
                "Child process survived cancellation."
            )
    finally:
        runner.cancel(build_id)

        if child_pid is None and child_pid_file.exists():
            child_pid = int(child_pid_file.read_text())

        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        with runner._lock:
            process = runner._processes.get(build_id)

        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)

        worker.join(timeout=5)


def test_set_phase_failure_releases_start_reservation(tmp_path, monkeypatch):
    """A phase update failure must not permanently block the build."""
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Phase Failure")["build_id"]

    original_set_phase = monitor.set_phase
    calls = 0

    def fail_once(session_id, phase):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("Simulated phase update failure")
        return original_set_phase(session_id, phase)

    monkeypatch.setattr(monitor, "set_phase", fail_once)

    with pytest.raises(RuntimeError, match="Simulated phase update failure"):
        runner.run(
            build_id,
            [sys.executable, "-c", "print('FIRST')"],
            tmp_path,
        )

    assert build_id not in runner._starting
    assert build_id not in runner._processes
    assert build_id not in runner._cancelled
    assert monitor.get_session(build_id)["status"] == "failed"

    new_build_id = monitor.create_session("Retry After Phase Failure")["build_id"]
    result = runner.run(
        new_build_id,
        [sys.executable, "-c", "print('SECOND')"],
        tmp_path,
    )

    assert result["status"] == "success"
    assert "SECOND" in monitor.read_log(new_build_id)


def test_output_failure_terminates_process_group(tmp_path, monkeypatch):
    """A logging failure must stop the process and release its registration."""
    import os
    import signal
    import threading
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Output Failure")["build_id"]

    original_append = monitor.append_output
    process_pid = None

    def failing_append(session_id, line):
        if "READY" in line:
            raise RuntimeError("Simulated log write failure")
        return original_append(session_id, line)

    monkeypatch.setattr(monitor, "append_output", failing_append)

    command = [
        sys.executable,
        "-u",
        "-c",
        (
            "import signal, time; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('READY', flush=True); "
            "time.sleep(30)"
        ),
    ]

    try:
        with pytest.raises(RuntimeError, match="Simulated log write failure"):
            runner.run(build_id, command, tmp_path)

        assert build_id not in runner._processes
        assert build_id not in runner._starting
        assert build_id not in runner._cancelled

        session = monitor.get_session(build_id)
        assert session["status"] == "failed"
    finally:
        with runner._lock:
            process = runner._processes.get(build_id)

        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_output_failure_kills_child_process(tmp_path, monkeypatch):
    """A logging failure must kill surviving children in the process group."""
    import os
    import signal
    import subprocess
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Child Cleanup")["build_id"]
    child_pid_file = tmp_path / "child.pid"

    original_append = monitor.append_output

    def fail_on_ready(session_id, line):
        if "READY" in line:
            raise RuntimeError("Simulated child cleanup log failure")
        return original_append(session_id, line)

    monkeypatch.setattr(monitor, "append_output", fail_on_ready)

    parent_script = """
import pathlib
import subprocess
import sys
import time

child = subprocess.Popen([
    sys.executable, "-c",
    "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
])
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
print("READY", flush=True)
time.sleep(30)
"""

    child_pid = None
    try:
        with pytest.raises(
            RuntimeError, match="Simulated child cleanup log failure"
        ):
            runner.run(
                build_id,
                [sys.executable, "-u", "-c", parent_script, str(child_pid_file)],
                tmp_path,
            )

        child_pid = int(child_pid_file.read_text())
        deadline = time.monotonic() + 3

        while time.monotonic() < deadline:
            try:
                state = (
                    tmp_path / "unused"
                )
                status = open(f"/proc/{child_pid}/stat").read()
                process_state = status.rsplit(")", 1)[1].split()[0]
                if process_state == "Z":
                    break
                os.kill(child_pid, 0)
            except (ProcessLookupError, FileNotFoundError):
                break
            time.sleep(0.05)
        else:
            pytest.fail("Child process survived the logging failure")

        assert monitor.get_session(build_id)["status"] == "failed"
        assert build_id not in runner._processes
        assert build_id not in runner._cancelled
    finally:
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_silent_process_timeout(tmp_path):
    """A timeout must terminate a process even when it produces no output."""
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Silent Timeout")["build_id"]

    started = time.monotonic()
    result = runner.run(
        build_id,
        [sys.executable, "-c", "import time; time.sleep(30)"],
        tmp_path,
        timeout_seconds=0.2,
    )
    elapsed = time.monotonic() - started

    assert elapsed < 5, f"Timed-out build took {elapsed:.2f} seconds"
    assert result["status"] == "failed"
    assert build_id not in runner._processes
    assert build_id not in runner._starting
    assert build_id not in runner._cancelled
    assert "timed out" in result["last_message"].lower()


def test_successful_process_with_timeout(tmp_path):
    """A build finishing before its deadline must remain successful."""
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Successful Timed Build")["build_id"]

    result = runner.run(
        build_id,
        [sys.executable, "-c", "print('BUILD_OK')"],
        tmp_path,
        timeout_seconds=5,
    )

    assert result["status"] == "success"
    assert "BUILD_OK" in monitor.read_log(build_id)
    assert "timed out" not in (result["last_message"] or "").lower()
    assert build_id not in runner._processes
    assert build_id not in runner._starting
    assert build_id not in runner._cancelled


def test_timeout_kills_child_process(tmp_path):
    """A timeout must terminate child processes in the build process group."""
    import os
    import signal
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Child Timeout")["build_id"]
    child_pid_file = tmp_path / "timeout_child.pid"

    parent_script = """
import pathlib
import subprocess
import sys
import time

child = subprocess.Popen([
    sys.executable, "-c",
    "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
])
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
print("CHILD_STARTED", flush=True)
time.sleep(30)
"""

    child_pid = None

    try:
        result = runner.run(
            build_id,
            [sys.executable, "-u", "-c", parent_script, str(child_pid_file)],
            tmp_path,
            timeout_seconds=1,
        )

        assert result["status"] == "failed"
        assert "timed out" in result["last_message"].lower()
        assert child_pid_file.exists()

        child_pid = int(child_pid_file.read_text())
        deadline = time.monotonic() + 3

        while time.monotonic() < deadline:
            try:
                with open(f"/proc/{child_pid}/stat") as proc_file:
                    status = proc_file.read()
                process_state = status.rsplit(")", 1)[1].split()[0]
                if process_state == "Z":
                    break
                os.kill(child_pid, 0)
            except (ProcessLookupError, FileNotFoundError):
                break
            time.sleep(0.05)
        else:
            pytest.fail("Child process survived the build timeout")

        assert build_id not in runner._processes
        assert build_id not in runner._starting
        assert build_id not in runner._cancelled
    finally:
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_timeout_clears_pending_cancellation(tmp_path, monkeypatch):
    """A timed-out build must not retain a pending cancellation marker."""
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Timeout Cancellation Cleanup")["build_id"]

    original_watch_timeout = runner._watch_timeout

    def watch_timeout_with_cancellation(
        current_build_id, process, timeout_seconds, finished, timed_out
    ):
        original_watch_timeout(
            current_build_id, process, timeout_seconds, finished, timed_out
        )
        if timed_out.is_set():
            with runner._lock:
                runner._cancelled.add(current_build_id)

    monkeypatch.setattr(
        runner, "_watch_timeout", watch_timeout_with_cancellation
    )

    result = runner.run(
        build_id,
        [sys.executable, "-c", "import time; time.sleep(30)"],
        tmp_path,
        timeout_seconds=0.2,
    )

    assert result["status"] == "failed"
    assert "timed out" in result["last_message"].lower()
    assert build_id not in runner._cancelled
    assert build_id not in runner._processes
    assert build_id not in runner._starting


@pytest.mark.parametrize(
    "timeout_seconds",
    [
        0,
        -1,
        -0.5,
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        False,
        "10",
    ],
)
def test_invalid_timeout_is_rejected(tmp_path, timeout_seconds):
    """Invalid timeout values must be rejected before starting a process."""
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Invalid Timeout")["build_id"]

    with pytest.raises(ValueError, match="timeout"):
        runner.run(
            build_id,
            [sys.executable, "-c", "print('SHOULD_NOT_RUN')"],
            tmp_path,
            timeout_seconds=timeout_seconds,
        )

    assert build_id not in runner._processes
    assert build_id not in runner._starting
    assert build_id not in runner._cancelled
    assert "SHOULD_NOT_RUN" not in monitor.read_log(build_id)


def test_watchdog_start_failure_terminates_process(tmp_path, monkeypatch):
    """A watchdog startup error must not leave the build process running."""
    import threading
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Watchdog Startup Failure")["build_id"]

    original_start = threading.Thread.start

    def failing_watchdog_start(thread):
        if thread._target == runner._watch_timeout:
            raise RuntimeError("Simulated watchdog startup failure")
        return original_start(thread)

    monkeypatch.setattr(threading.Thread, "start", failing_watchdog_start)

    started = time.monotonic()

    with pytest.raises(RuntimeError, match="watchdog startup failure"):
        runner.run(
            build_id,
            [sys.executable, "-c", "import time; time.sleep(30)"],
            tmp_path,
            timeout_seconds=1,
        )

    assert time.monotonic() - started < 5
    assert monitor.get_session(build_id)["status"] == "failed"
    assert build_id not in runner._processes
    assert build_id not in runner._starting
    assert build_id not in runner._cancelled


def test_process_registration_failure_terminates_process(tmp_path):
    """A registration error must terminate the already started process."""
    import time

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Registration Failure")["build_id"]

    class FailingProcessRegistry(dict):
        def __setitem__(self, key, value):
            raise RuntimeError("Simulated process registration failure")

    runner._processes = FailingProcessRegistry()

    started = time.monotonic()

    with pytest.raises(RuntimeError, match="process registration failure"):
        runner.run(
            build_id,
            [sys.executable, "-c", "import time; time.sleep(30)"],
            tmp_path,
            timeout_seconds=1,
        )

    assert time.monotonic() - started < 5
    assert monitor.get_session(build_id)["status"] == "failed"
    assert build_id not in runner._processes
    assert build_id not in runner._starting
    assert build_id not in runner._cancelled


def test_log_oserror_is_not_reported_as_start_failure(tmp_path, monkeypatch):
    """A log write error after process start must be an execution error."""
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Log Write Failure")["build_id"]

    def failing_append_output(current_build_id, line):
        raise OSError("Simulated log write failure")

    monkeypatch.setattr(monitor, "append_output", failing_append_output)

    with pytest.raises(OSError, match="Simulated log write failure"):
        runner.run(
            build_id,
            [sys.executable, "-u", "-c", "print('READY', flush=True)"],
            tmp_path,
        )

    result = monitor.get_session(build_id)

    assert result["status"] == "failed"
    assert "Unexpected build execution error" in result["last_message"]
    assert "Simulated log write failure" in result["last_message"]
    assert build_id not in runner._processes
    assert build_id not in runner._starting
    assert build_id not in runner._cancelled



def test_workspace_descriptor_survives_path_replacement(tmp_path):
    """A replaced pathname must not redirect execution to another directory."""
    import os

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Descriptor Workspace")["build_id"]

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "marker.txt").write_text("ORIGINAL", encoding="utf-8")

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "marker.txt").write_text("OUTSIDE", encoding="utf-8")

    fd = os.open(
        workspace,
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
    )

    try:
        workspace.rename(tmp_path / "moved-workspace")
        workspace.symlink_to(outside, target_is_directory=True)

        result = runner._run_internal(
            build_id,
            [
                sys.executable,
                "-c",
                "from pathlib import Path; "
                "print(Path('marker.txt').read_text())",
            ],
            workspace,
            _workspace_fd=fd,
        )
    finally:
        os.close(fd)

    assert result["status"] == "success"
    log = monitor.read_log(build_id)
    assert "ORIGINAL" in log
    assert "OUTSIDE" not in log


def test_workspace_descriptor_rejects_regular_file(tmp_path):
    """A file descriptor must not be accepted as a workspace directory."""
    import os

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session("Invalid Descriptor")["build_id"]

    regular_file = tmp_path / "regular.txt"
    regular_file.write_text("not a directory", encoding="utf-8")

    fd = os.open(regular_file, os.O_RDONLY)

    try:
        with pytest.raises(ValueError, match="directory"):
            runner._run_internal(
                build_id,
                [sys.executable, "-c", "print('SHOULD_NOT_RUN')"],
                tmp_path,
                _workspace_fd=fd,
            )
    finally:
        os.close(fd)

    assert "SHOULD_NOT_RUN" not in monitor.read_log(build_id)



def test_run_managed_uses_assigned_workspace(tmp_path, monkeypatch):
    from app.core import config

    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(config, "WORKSPACE_DIR", root)

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session(
        "Managed Build", source_id="oscam-main"
    )["build_id"]

    workspace = root / build_id
    workspace.mkdir()
    (workspace / "marker.txt").write_text(
        "MANAGED_WORKSPACE", encoding="utf-8"
    )
    monitor.assign_workspace(build_id, str(workspace))

    result = runner.run_managed(
        build_id,
        [
            sys.executable,
            "-c",
            "from pathlib import Path; "
            "print(Path('marker.txt').read_text())",
        ],
    )

    assert result["status"] == "success"
    assert "MANAGED_WORKSPACE" in monitor.read_log(build_id)


def test_run_managed_rejects_unassigned_workspace(tmp_path):
    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session(
        "Unassigned Managed Build", source_id="oscam-main"
    )["build_id"]

    with pytest.raises(ValueError, match="no assigned workspace"):
        runner.run_managed(
            build_id,
            [sys.executable, "-c", "print('SHOULD_NOT_RUN')"],
        )

    assert "SHOULD_NOT_RUN" not in monitor.read_log(build_id)


def test_run_managed_rejects_tampered_workspace(tmp_path, monkeypatch):
    from app.core import config

    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(config, "WORKSPACE_DIR", root)

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session(
        "Tampered Managed Build", source_id="oscam-main"
    )["build_id"]

    outside = tmp_path / "outside"
    outside.mkdir()
    monitor.assign_workspace(build_id, str(outside))

    with pytest.raises(ValueError, match="does not match"):
        runner.run_managed(
            build_id,
            [sys.executable, "-c", "print('SHOULD_NOT_RUN')"],
        )

    assert "SHOULD_NOT_RUN" not in monitor.read_log(build_id)



def test_run_managed_survives_workspace_path_replacement(
    tmp_path, monkeypatch
):
    """Managed execution must retain the opened workspace identity."""
    from contextlib import contextmanager
    from app.core import config
    from app.services.build_engine.workspace_manager import (
        BuildWorkspaceManager,
    )

    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(config, "WORKSPACE_DIR", root)

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session(
        "Managed Replacement", source_id="oscam-main"
    )["build_id"]

    workspace = root / build_id
    workspace.mkdir()
    (workspace / "marker.txt").write_text(
        "ORIGINAL_MANAGED", encoding="utf-8"
    )
    monitor.assign_workspace(build_id, str(workspace))

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "marker.txt").write_text(
        "WRONG_WORKSPACE", encoding="utf-8"
    )

    original_open = BuildWorkspaceManager.open_workspace

    @contextmanager
    def replace_after_open(self, requested_id):
        with original_open(self, requested_id) as fd:
            workspace.rename(root / "moved-workspace")
            workspace.symlink_to(
                outside, target_is_directory=True
            )
            yield fd

    monkeypatch.setattr(
        BuildWorkspaceManager,
        "open_workspace",
        replace_after_open,
    )

    result = runner.run_managed(
        build_id,
        [
            sys.executable,
            "-c",
            "from pathlib import Path; "
            "print(Path('marker.txt').read_text())",
        ],
    )

    assert result["status"] == "success"

    log = monitor.read_log(build_id)
    assert "ORIGINAL_MANAGED" in log
    assert "WRONG_WORKSPACE" not in log



def test_run_managed_rejects_concurrent_start(tmp_path, monkeypatch):
    """Only one managed process may run for a build session."""
    import threading
    import time
    from app.core import config

    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(config, "WORKSPACE_DIR", root)

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)

    build_id = monitor.create_session(
        "Concurrent Managed Build", source_id="oscam-main"
    )["build_id"]

    workspace = root / build_id
    workspace.mkdir()
    monitor.assign_workspace(build_id, str(workspace))

    started = threading.Event()
    results = []
    errors = []

    def first_run():
        try:
            results.append(
                runner.run_managed(
                    build_id,
                    [
                        sys.executable,
                        "-u",
                        "-c",
                        "import time; "
                        "print('FIRST_STARTED', flush=True); "
                        "time.sleep(1.5)",
                    ],
                )
            )
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=first_run)
    thread.start()

    try:
        deadline = time.monotonic() + 5

        while time.monotonic() < deadline:
            if "FIRST_STARTED" in monitor.read_log(build_id):
                started.set()
                break
            time.sleep(0.02)

        assert started.is_set(), "First process did not start."

        with pytest.raises(ValueError):
            runner.run_managed(
                build_id,
                [
                    sys.executable,
                    "-c",
                    "print('SECOND_STARTED')",
                ],
            )
    finally:
        thread.join(timeout=10)

    assert not thread.is_alive()
    assert not errors
    assert len(results) == 1
    assert results[0]["status"] == "success"

    log = monitor.read_log(build_id)
    assert log.count("FIRST_STARTED") == 1
    assert "SECOND_STARTED" not in log



def test_run_managed_handles_missing_executable(tmp_path, monkeypatch):
    """A failed process start must release the workspace descriptor."""
    import os
    from app.core import config
    from app.services.build_engine.workspace_manager import (
        BuildWorkspaceManager,
    )

    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(config, "WORKSPACE_DIR", root)

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)

    build_id = monitor.create_session(
        "Missing Executable", source_id="oscam-main"
    )["build_id"]

    workspace = root / build_id
    workspace.mkdir()
    monitor.assign_workspace(build_id, str(workspace))

    opened_fds = []
    original_open = BuildWorkspaceManager.open_workspace

    from contextlib import contextmanager

    @contextmanager
    def track_workspace_fd(self, requested_id):
        with original_open(self, requested_id) as fd:
            opened_fds.append(fd)
            yield fd

    monkeypatch.setattr(
        BuildWorkspaceManager,
        "open_workspace",
        track_workspace_fd,
    )

    try:
        result = runner.run_managed(
            build_id,
            [str(tmp_path / "nonexistent-executable")],
        )
    except OSError:
        result = None

    assert opened_fds

    for fd in opened_fds:
        with pytest.raises(OSError):
            os.fstat(fd)

    session = monitor.get_session(build_id)
    assert session["status"] != "running"

    if result is not None:
        assert result["status"] != "success"



def test_public_run_rejects_workspace_descriptor(tmp_path):
    """The public runner must not expose descriptor-based execution."""
    import inspect
    import os

    assert "_workspace_fd" not in inspect.signature(
        BuildRunner.run
    ).parameters

    monitor = BuildLogMonitor(tmp_path / "logs")
    runner = BuildRunner(monitor)
    build_id = monitor.create_session(
        "Public Runner Boundary"
    )["build_id"]

    fd = os.open(
        tmp_path,
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
    )

    try:
        with pytest.raises(TypeError, match="_workspace_fd"):
            runner.run(
                build_id,
                [sys.executable, "-c", "print('SHOULD_NOT_RUN')"],
                tmp_path,
                _workspace_fd=fd,
            )
    finally:
        os.close(fd)

    assert monitor.get_session(build_id)["status"] == "running"
    assert "SHOULD_NOT_RUN" not in monitor.read_log(build_id)
