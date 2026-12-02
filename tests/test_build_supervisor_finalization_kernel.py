"""Real kernel tests for exclusive supervisor finalization."""

import os
import sys
import time
import select
import subprocess

import pytest

from app.core.instance_lock import runtime_instance_lock
from app.core.process_reservation import (
    reserve_process_start,
    load_reservation,
)
from app.core.process_registration import load_registration
from app.core.process_supervisor_start import (
    ProtectedSupervisorStart,
)
from app.core.process_supervisor_finalization import (
    finalize_supervisor,
    SupervisorFinalizationError,
)


BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with runtime_instance_lock(
        tmp_path / "runtime"
    ) as root:
        reservation = reserve_process_start(
            root, BUILD_ID
        )

        owner = ProtectedSupervisorStart()

        try:
            yield owner, root, reservation, workspace

        finally:
            owner.close()

            child = owner.process

            if child is not None:
                try:
                    child.communicate(timeout=12)
                except subprocess.TimeoutExpired:
                    pytest.fail(
                        "Supervisor cleanup deadline exceeded."
                    )


def prepare(environment, source, *, timeout=5):
    owner, root, reservation, workspace = environment

    owner.prepare(
        root,
        reservation,
        [sys.executable, "-I", "-S", "-c", source],
        workdir=workspace,
        timeout_seconds=timeout,
        grace_seconds=0.3,
        cleanup_seconds=3,
    )

    return owner


def observe_exit(owner, timeout=12):
    """Observe termination without consuming wait evidence."""

    process = owner.process

    assert process.returncode is None

    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        result = os.waitid(
            os.P_PID,
            process.pid,
            os.WEXITED | os.WNOHANG | os.WNOWAIT,
        )

        if result is not None:
            assert result.si_pid == process.pid
            assert process.returncode is None
            return result

        time.sleep(0.02)

    pytest.fail("Supervisor exit observation timed out.")


def complete(owner):
    observe_exit(owner)

    result = finalize_supervisor(owner)

    assert owner.process.returncode == 0
    assert owner.state == "completed"

    assert result.confirmed_exit.pid == owner.process.pid
    assert result.confirmed_exit.returncode == 0

    assert result.report.supervisor_pid == owner.process.pid
    assert result.report.no_children_remaining is True

    return result


def await_ready(owner):
    """Wait for synthetic child readiness without reaping."""

    stream = owner.process.stdout

    readable, _, _ = select.select(
        [stream], [], [], 5
    )

    assert readable, "Synthetic child readiness timed out."

    assert stream.readline().strip() == "READY"


def assert_reaped(owner):
    with pytest.raises(ChildProcessError):
        os.waitid(
            os.P_PID,
            owner.process.pid,
            os.WEXITED | os.WNOHANG | os.WNOWAIT,
        )


def test_real_successful_finalization(environment):
    owner = prepare(
        environment,
        "raise SystemExit(0)",
    )

    owner.release()

    result = complete(owner)

    assert result.publication_allowed

    assert_reaped(owner)


@pytest.mark.parametrize("code", [
    1, 7, 125, 255,
])
def test_real_failed_build_finalization(environment, code):
    owner = prepare(
        environment,
        f"raise SystemExit({code})",
    )

    owner.release()

    result = complete(owner)

    assert result.report.returncode == code
    assert not result.publication_allowed

    assert_reaped(owner)


def test_real_duplicate_finalization_refused(environment):
    owner = prepare(
        environment,
        "raise SystemExit(0)",
    )

    owner.release()
    complete(owner)

    with pytest.raises(SupervisorFinalizationError):
        finalize_supervisor(owner)


def test_real_external_reaping_refused(environment):
    owner = prepare(
        environment,
        "raise SystemExit(0)",
    )

    owner.release()

    # Deliberately violate exclusive wait ownership.
    owner.process.communicate(timeout=12)

    with pytest.raises(SupervisorFinalizationError):
        finalize_supervisor(owner)


def test_real_running_supervisor_refused(environment):
    owner = prepare(
        environment,
        "import time; time.sleep(20)",
    )

    owner.release()

    with pytest.raises(SupervisorFinalizationError):
        finalize_supervisor(owner)

    assert owner.state == "failed"


@pytest.mark.parametrize("reason", [
    "cancelled",
    "shutdown",
])
def test_real_controlled_stop_finalization(
    environment, reason
):
    owner = prepare(
        environment,
        "import time; "
        "print('READY', flush=True); "
        "time.sleep(20)",
    )

    owner.release()

    await_ready(owner)

    assert owner.request_stop(reason) is True

    result = complete(owner)

    assert result.report.stop_reason == reason
    assert not result.publication_allowed

    assert_reaped(owner)


def test_real_timeout_finalization(environment):
    owner = prepare(
        environment,
        "import time; time.sleep(20)",
        timeout=0.5,
    )

    owner.release()

    result = complete(owner)

    assert result.report.stop_reason == "timeout"
    assert not result.publication_allowed

    assert_reaped(owner)


def test_real_sigterm_resistant_child(environment):
    owner = prepare(
        environment,
        "import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('READY', flush=True); "
        "time.sleep(20)",
    )

    owner.release()

    await_ready(owner)

    owner.request_stop("cancelled")

    result = complete(owner)

    assert result.report.returncode == -9
    assert result.report.stop_reason == "cancelled"
    assert not result.publication_allowed

    assert_reaped(owner)


def test_real_aborted_start_not_finalized(environment):
    owner = prepare(
        environment,
        "raise SystemExit(0)",
    )

    owner.abort()

    observe_exit(owner)

    with pytest.raises(SupervisorFinalizationError):
        finalize_supervisor(owner)


def test_real_persistent_evidence_preserved(environment):
    owner, root, reservation, _ = environment

    prepare(
        environment,
        "raise SystemExit(0)",
    )

    owner.release()

    result = complete(owner)

    assert result.publication_allowed

    assert load_reservation(
        root, BUILD_ID
    ) == reservation

    assert load_registration(
        root, BUILD_ID
    ) == owner.registered.registration


def test_real_handle_remains_open_until_close(environment):
    owner = prepare(
        environment,
        "raise SystemExit(0)",
    )

    owner.release()
    complete(owner)

    assert not owner.handle.closed

    owner.close()

    assert owner.handle.closed


def test_real_report_not_received_twice(environment):
    owner = prepare(
        environment,
        "raise SystemExit(0)",
    )

    owner.release()
    complete(owner)

    with pytest.raises(RuntimeError):
        owner.receive_report()


def test_real_repeated_nonconsuming_observation(environment):
    owner = prepare(
        environment,
        "raise SystemExit(0)",
    )

    owner.release()

    first = observe_exit(owner)
    second = observe_exit(owner)

    assert first.si_pid == second.si_pid
    assert first.si_status == second.si_status
    assert first.si_code == second.si_code

    assert owner.process.returncode is None

    assert complete(owner).publication_allowed

    assert_reaped(owner)


def test_real_adopted_descendant_blocks_publication(
    environment
):
    descendant = (
        "import time; "
        "print('DESCENDANT_READY', flush=True); "
        "time.sleep(20)"
    )

    source = (
        "import subprocess, sys; "
        "child = subprocess.Popen("
        "[sys.executable, '-I', '-S', '-c', "
        + repr(descendant)
        + "], start_new_session=True, "
        "stdout=subprocess.PIPE, text=True); "
        "assert child.stdout.readline().strip() "
        "== 'DESCENDANT_READY'"
    )

    owner = prepare(environment, source)

    owner.release()

    result = complete(owner)

    assert result.report.returncode == 0
    assert result.report.reaped_children
    assert not result.publication_allowed

    assert_reaped(owner)
