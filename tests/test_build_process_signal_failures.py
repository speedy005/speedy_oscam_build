"""Offline tests for unresolved process signalling failures."""

import signal
import threading
from unittest.mock import Mock

import pytest

from app.core.process_handle import ProcessHandleError
from app.services.build_engine.runner import BuildRunner


BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path):
    monitor = Mock()
    monitor.get_session.return_value = {
        "status": "running",
    }

    backend = BuildRunner(
        monitor, process_root=tmp_path
    )

    process = Mock()
    handle = Mock()

    handle.send_group_signal.side_effect = (
        ProcessHandleError("simulated signal failure")
    )

    backend._processes[BUILD_ID] = process
    backend._handles[BUILD_ID] = handle

    return backend, process, handle


def test_signal_failure_is_recorded(environment):
    backend, process, handle = environment

    with pytest.raises(ProcessHandleError):
        backend._signal_build_process(
            BUILD_ID, process, signal.SIGTERM
        )

    assert BUILD_ID in backend.process_signal_failures()


def test_timeout_failure_is_recorded(environment):
    backend, process, handle = environment
    finished = threading.Event()
    timed_out = threading.Event()

    backend._watch_timeout(
        BUILD_ID, process, 0, finished, timed_out
    )

    assert timed_out.is_set()
    assert BUILD_ID in backend.process_signal_failures()


def test_escalation_failure_is_recorded(environment):
    backend, process, handle = environment
    backend._cancelled.add(BUILD_ID)

    backend._escalate_termination(
        BUILD_ID, process, grace_seconds=0
    )

    assert BUILD_ID in backend.process_signal_failures()


def test_shutdown_blocks_after_signal_failure(environment):
    backend, process, handle = environment

    with pytest.raises(ProcessHandleError):
        backend.cancel(BUILD_ID)

    backend._processes.clear()
    backend._handles.clear()

    assert backend.shutdown(timeout_seconds=0.01) == 1


def test_failure_snapshot_cannot_clear_guard(environment):
    backend, process, handle = environment

    with pytest.raises(ProcessHandleError):
        backend.cancel(BUILD_ID)

    snapshot = backend.process_signal_failures()
    snapshot.clear()

    assert BUILD_ID in backend.process_signal_failures()


def test_new_build_blocked_after_signal_failure(
    environment, tmp_path
):
    backend, process, handle = environment

    with pytest.raises(ProcessHandleError):
        backend.cancel(BUILD_ID)

    with pytest.raises(
        ProcessHandleError,
        match="Unresolved process signal failures",
    ):
        backend.run(
            "b" * 32,
            ["simulated-command"],
            tmp_path,
        )
