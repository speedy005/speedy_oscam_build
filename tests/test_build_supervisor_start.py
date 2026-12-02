"""Kernel integration tests for registered supervisor starts."""

import sys
import subprocess
from unittest.mock import Mock

import pytest

from app.core import process_supervisor_start as module
from app.core.instance_lock import runtime_instance_lock
from app.core.process_reservation import (
    reserve_process_start,
    load_reservation,
)
from app.core.process_registration import load_registration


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

        owner = module.ProtectedSupervisorStart()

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
                        "Supervisor cleanup exceeded deadline."
                    )


def prepare(environment, source=None):
    owner, root, reservation, workspace = environment

    if source is None:
        source = (
            "from pathlib import Path; "
            "Path('executed.txt').write_text('OK')"
        )

    return owner.prepare(
        root,
        reservation,
        [sys.executable, "-I", "-S", "-c", source],
        workdir=workspace,
        timeout_seconds=4,
        grace_seconds=0.3,
        cleanup_seconds=3,
    )


def finish(owner):
    output, _ = owner.process.communicate(timeout=12)
    return output


def test_initial_state():
    owner = module.ProtectedSupervisorStart()

    assert owner.state == "new"
    assert owner.process is None

    owner.close()

    assert owner.state == "closed"


def test_release_before_registration_refused():
    owner = module.ProtectedSupervisorStart()

    try:
        with pytest.raises(module.SupervisorStartError):
            owner.release()
    finally:
        owner.close()


def test_registration_before_execution(environment):
    owner, root, reservation, workspace = environment

    assert prepare(environment) is owner

    assert owner.state == "registered"
    assert owner.gate.state == "waiting"
    assert not owner.handle.closed
    assert owner.process.poll() is None

    assert not (workspace / "executed.txt").exists()

    assert load_reservation(
        root, BUILD_ID
    ) == reservation

    registration = load_registration(
        root, BUILD_ID
    )

    assert registration == owner.registered.registration
    assert registration.pid == owner.process.pid


def test_release_and_receive(environment):
    owner, root, reservation, workspace = environment

    prepare(environment)

    owner.release()

    assert owner.state == "released"

    finish(owner)

    assert owner.process.returncode == 0

    report = owner.receive_report()

    assert report.publication_allowed
    assert report.no_children_remaining is True
    assert report.supervisor_pid == owner.process.pid

    assert owner.state == "completed"
    assert (workspace / "executed.txt").read_text() == "OK"

    # No automatic journal release.
    assert load_reservation(root, BUILD_ID) == reservation
    assert load_registration(root, BUILD_ID) is not None


def test_duplicate_prepare_refused(environment):
    prepare(environment)

    with pytest.raises(module.SupervisorStartError):
        prepare(environment)


def test_duplicate_release_refused(environment):
    owner = prepare(environment)

    owner.release()

    with pytest.raises(module.SupervisorStartError):
        owner.release()

    finish(owner)

    assert owner.receive_report().publication_allowed


def test_report_before_release_refused(environment):
    owner = prepare(environment)

    with pytest.raises(module.SupervisorStartError):
        owner.receive_report()


def test_report_before_reaping_refused(environment):
    owner = prepare(
        environment,
        "import time; time.sleep(0.5)",
    )

    owner.release()

    with pytest.raises(module.SupervisorStartError):
        owner.receive_report()

    finish(owner)

    assert owner.receive_report().publication_allowed


def test_report_single_use(environment):
    owner = prepare(environment)

    owner.release()
    finish(owner)
    owner.receive_report()

    with pytest.raises(module.SupervisorStartError):
        owner.receive_report()


def test_abort_before_release(environment):
    owner, root, reservation, workspace = environment

    prepare(environment)

    owner.abort()
    owner.abort()

    assert owner.state == "aborted"

    finish(owner)

    assert owner.process.returncode == 125
    assert not (workspace / "executed.txt").exists()

    assert load_reservation(root, BUILD_ID) == reservation
    assert load_registration(root, BUILD_ID) is not None


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown",
])
def test_stop_before_release(environment, reason):
    owner, _, _, workspace = environment

    prepare(environment)

    assert owner.request_stop(reason) is True
    assert owner.state == "aborted"

    finish(owner)

    assert not (workspace / "executed.txt").exists()


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown",
])
def test_stop_after_release(environment, reason):
    owner = prepare(
        environment,
        "import time; time.sleep(20)",
    )

    owner.release()

    assert owner.request_stop(reason) is True

    finish(owner)

    report = owner.receive_report()

    assert report.stop_reason == reason
    assert report.no_children_remaining is True
    assert not report.publication_allowed


def test_abort_after_release_refused(environment):
    owner = prepare(environment)

    owner.release()

    with pytest.raises(module.SupervisorStartError):
        owner.abort()

    finish(owner)

    assert owner.receive_report().publication_allowed


def test_failed_build_blocks_publication(environment):
    owner = prepare(
        environment,
        "raise SystemExit(7)",
    )

    owner.release()
    finish(owner)

    report = owner.receive_report()

    assert report.returncode == 7
    assert not report.publication_allowed


def test_registration_failure_blocks_execution(
    environment, monkeypatch
):
    owner, root, reservation, workspace = environment

    error = RuntimeError(
        "Simulated registration failure."
    )

    monkeypatch.setattr(
        module,
        "register_supervisor",
        Mock(side_effect=error),
    )

    with pytest.raises(RuntimeError) as result:
        prepare(environment)

    assert result.value is error
    assert owner.state == "failed"

    finish(owner)

    assert owner.process.returncode == 125
    assert not (workspace / "executed.txt").exists()
    assert load_reservation(root, BUILD_ID) == reservation

    with pytest.raises(module.SupervisorStartError):
        owner.release()


def test_handle_failure_blocks_execution(
    environment, monkeypatch
):
    owner, root, reservation, workspace = environment

    monkeypatch.setattr(
        module,
        "ProcessHandle",
        Mock(side_effect=RuntimeError(
            "Simulated handle failure."
        )),
    )

    with pytest.raises(RuntimeError):
        prepare(environment)

    finish(owner)

    assert owner.state == "failed"
    assert owner.process.returncode == 125
    assert not (workspace / "executed.txt").exists()

    assert load_registration(root, BUILD_ID) is not None
    assert load_reservation(root, BUILD_ID) == reservation


def test_receiver_binding_failure_blocks_execution(
    environment, monkeypatch
):
    owner, _, _, workspace = environment

    monkeypatch.setattr(
        module.SupervisorReportReceiver,
        "bind_process",
        Mock(side_effect=RuntimeError(
            "Simulated receiver failure."
        )),
    )

    with pytest.raises(RuntimeError):
        prepare(environment)

    finish(owner)

    assert owner.state == "failed"
    assert owner.process.returncode == 125
    assert not (workspace / "executed.txt").exists()


def test_close_before_release(environment):
    owner, _, _, workspace = environment

    prepare(environment)

    owner.close()
    owner.close()

    finish(owner)

    assert owner.state == "closed"
    assert owner.handle.closed
    assert not (workspace / "executed.txt").exists()


def test_close_after_release_requests_parent_lost(
    environment
):
    owner = prepare(
        environment,
        "import time; time.sleep(20)",
    )

    owner.release()
    owner.close()

    finish(owner)

    assert owner.process.returncode == 0
    assert owner.state == "closed"


def test_no_process_group_signalling(
    environment, monkeypatch
):
    forbidden = Mock(side_effect=AssertionError(
        "Supervisor group signalling forbidden."
    ))

    monkeypatch.setattr(
        module.ProcessHandle,
        "send_group_signal",
        forbidden,
    )

    owner = prepare(
        environment,
        "import time; time.sleep(20)",
    )

    owner.release()
    owner.request_stop("shutdown")

    finish(owner)

    assert owner.receive_report().stop_reason == "shutdown"

    forbidden.assert_not_called()
