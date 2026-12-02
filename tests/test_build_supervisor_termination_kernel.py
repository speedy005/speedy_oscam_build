"""Real Linux PIDFD termination integration tests."""

import os
import select
import signal
import subprocess
import sys
import time

from contextlib import contextmanager

import pytest

from app.core.process_supervisor_control import (
    SupervisorControl,
    SupervisorControlState,
)
from app.core.process_supervisor_termination import (
    SupervisorChildTermination,
    SupervisorTerminationError,
)


TERMINATING = SupervisorControlState(
    "terminating", "cancelled", True, False, False
)

ESCALATING = SupervisorControlState(
    "escalating", "cancelled", True, True, False
)

RUNNING = SupervisorControlState(
    "running", None, False, False, False
)

UNRESOLVED = SupervisorControlState(
    "unresolved", "cancelled", True, True, True
)


@contextmanager
def managed_test_child(*, ignore_term=False):
    source = (
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, "
        + (
            "signal.SIG_IGN"
            if ignore_term
            else "signal.SIG_DFL"
        )
        + ")\n"
        "print('READY', flush=True)\n"
        "time.sleep(30)\n"
    )

    child = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", source],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        close_fds=True,
        start_new_session=True,
    )

    try:
        ready, _, _ = select.select(
            [child.stdout], [], [], 5
        )

        assert ready, "Test child startup timed out."

        assert child.stdout.readline() == b"READY\n"

        yield child

    finally:
        try:
            if child.poll() is None:
                child.kill()

            child.wait(timeout=5)

        finally:
            child.stdout.close()
            child.stderr.close()


def test_real_pidfd_support():
    assert callable(
        getattr(os, "pidfd_open", None)
    )

    assert callable(
        getattr(signal, "pidfd_send_signal", None)
    )


def test_real_running_child_remains_alive():
    with managed_test_child() as child:
        with SupervisorChildTermination(child) as owner:
            assert owner.apply(RUNNING) == "running"
            assert child.poll() is None


def test_real_sigterm_delivery():
    with managed_test_child() as child:
        with SupervisorChildTermination(child) as owner:
            result = owner.apply(TERMINATING)

            assert result == "termination_requested"

            assert child.wait(timeout=5) == (
                -signal.SIGTERM
            )

            assert owner.apply(TERMINATING) == (
                "child_exited"
            )


def test_real_sigkill_delivery():
    with managed_test_child() as child:
        with SupervisorChildTermination(child) as owner:
            assert owner.apply(ESCALATING) == (
                "kill_requested"
            )

            assert child.wait(timeout=5) == (
                -signal.SIGKILL
            )


def test_real_sigterm_ignored_then_escalated():
    with managed_test_child(ignore_term=True) as child:
        with SupervisorChildTermination(child) as owner:
            assert owner.apply(TERMINATING) == (
                "termination_requested"
            )

            with pytest.raises(subprocess.TimeoutExpired):
                child.wait(timeout=0.1)

            assert owner.apply(ESCALATING) == (
                "kill_requested"
            )

            assert child.wait(timeout=5) == (
                -signal.SIGKILL
            )


def test_real_signal_does_not_affect_other_child():
    with managed_test_child() as first:
        with managed_test_child() as second:
            with SupervisorChildTermination(first) as owner:
                owner.apply(ESCALATING)

                assert first.wait(timeout=5) == (
                    -signal.SIGKILL
                )

                assert second.poll() is None


def test_real_exited_child_is_not_signalled():
    with managed_test_child() as child:
        child.terminate()

        assert child.wait(timeout=5) == (
            -signal.SIGTERM
        )

        with SupervisorChildTermination(child) as owner:
            assert owner.apply(ESCALATING) == (
                "child_exited"
            )


def test_real_closed_handle_blocks_signalling():
    with managed_test_child() as child:
        with SupervisorChildTermination(child) as owner:
            owner.close()

            with pytest.raises(SupervisorTerminationError):
                owner.apply(ESCALATING)

            assert child.poll() is None


def test_real_expired_deadline_blocks_signalling():
    with managed_test_child() as child:
        with SupervisorChildTermination(child) as owner:
            with pytest.raises(SupervisorTerminationError):
                owner.apply(UNRESOLVED)

            assert child.poll() is None


def test_real_timeout_and_escalation():
    with managed_test_child(ignore_term=True) as child:
        with SupervisorChildTermination(child) as owner:
            control = SupervisorControl(
                timeout_seconds=0.05,
                grace_seconds=0.1,
                cleanup_seconds=5,
            )

            deadline = time.monotonic() + 4
            observed_stop = False

            while time.monotonic() < deadline:
                state = control.snapshot()

                if state.reason == "timeout":
                    observed_stop = True

                owner.apply(state)

                if child.poll() is not None:
                    break

                time.sleep(0.01)

            assert observed_stop is True

            assert child.wait(timeout=5) == (
                -signal.SIGKILL
            )


def test_real_pidfd_descriptor_cleanup():
    with managed_test_child() as child:
        with SupervisorChildTermination(child) as owner:
            descriptor = owner._fd

            assert type(descriptor) is int

            os.fstat(descriptor)

            assert os.get_inheritable(
                descriptor
            ) is False

            owner.close()

            with pytest.raises(OSError):
                os.fstat(descriptor)

            assert child.poll() is None
