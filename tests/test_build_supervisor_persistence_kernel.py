"""Real supervisor completion and journal integration tests."""

import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.instance_lock import runtime_instance_lock
from app.core.process_reservation import reserve_process_start
from app.core.process_supervisor_start import (
    ProtectedSupervisorStart,
)
from app.core.process_supervisor_output import (
    collect_supervisor_output,
)
from app.core.process_supervisor_persistence import (
    finalize_and_persist_supervisor,
)
from app.core.process_completion_record import (
    load_completion,
)
from app.core.process_recovery import (
    inspect_process_recovery,
)
from app.core.process_release import (
    release_completed_process,
)
from app.core import process_supervisor_persistence as module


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

        env = SimpleNamespace(
            root=root,
            reservation=reservation,
            owner=owner,
            workspace=workspace,
            output=[],
        )

        try:
            yield env

        finally:
            owner.close()

            if owner.process is not None:
                owner.process.communicate(timeout=12)


def start(env, source, *, timeout=5):
    env.owner.prepare(
        env.root,
        env.reservation,
        [
            sys.executable,
            "-I", "-S", "-c", source,
        ],
        workdir=env.workspace,
        timeout_seconds=timeout,
        grace_seconds=0.3,
        cleanup_seconds=3,
    )

    env.owner.release()


def drain(env):
    collect_supervisor_output(
        env.owner,
        env.output.append,
    )

    assert env.owner.process.returncode is None


def persist(env):
    return finalize_and_persist_supervisor(
        env.root,
        env.reservation,
        env.owner,
    )


def complete(env, source, *, timeout=5):
    start(env, source, timeout=timeout)
    drain(env)
    return persist(env)


def verify_journal(env, result):
    record = load_completion(
        env.root, BUILD_ID
    )

    assert record == result.completion
    assert record.build_id == BUILD_ID
    assert record.token == env.reservation.token
    assert record.pid == env.owner.process.pid
    assert record.status == "child_reaped"
    assert record.returncode == 0
    assert record.descendants_verified is False

    recovery = inspect_process_recovery(
        env.root
    )

    assert recovery.status == "children_reaped"
    assert recovery.recovery_allowed is False
    assert len(recovery.entries) == 1

    entry = recovery.entries[0]

    assert entry.build_id == BUILD_ID
    assert entry.pid == record.pid
    assert entry.returncode == 0
    assert entry.descendants_verified is False


def test_real_successful_completion(environment):
    result = complete(
        environment,
        "print('SUCCESS')",
    )

    assert result.publication_allowed
    assert result.finalized.report.returncode == 0
    assert environment.owner.state == "completed"
    assert "".join(environment.output) == "SUCCESS\n"

    verify_journal(environment, result)


@pytest.mark.parametrize("code", [
    1, 7, 125, 255,
])
def test_real_failed_build_completion(
    environment, code
):
    result = complete(
        environment,
        f"raise SystemExit({code})",
    )

    assert not result.publication_allowed
    assert result.finalized.report.returncode == code

    verify_journal(environment, result)


@pytest.mark.parametrize("signum", [9, 15])
def test_real_signalled_build_completion(
    environment, signum
):
    result = complete(
        environment,
        f"import os; os.kill(os.getpid(), {signum})",
    )

    assert not result.publication_allowed
    assert result.finalized.report.returncode == -signum

    verify_journal(environment, result)


def test_real_timeout_completion(environment):
    result = complete(
        environment,
        "import time; time.sleep(8)",
        timeout=0.5,
    )

    assert not result.publication_allowed
    assert result.finalized.report.stop_reason == "timeout"

    verify_journal(environment, result)


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown",
])
def test_real_controlled_stop_completion(
    environment, reason
):
    start(
        environment,
        "import time; time.sleep(8)",
    )

    environment.owner.request_stop(reason)

    drain(environment)

    result = persist(environment)

    assert not result.publication_allowed
    assert result.finalized.report.stop_reason == reason

    verify_journal(environment, result)


def test_real_completion_not_written_before_finalize(
    environment
):
    start(environment, "print('READY')")
    drain(environment)

    assert load_completion(
        environment.root, BUILD_ID
    ) is None

    result = persist(environment)

    verify_journal(environment, result)


def test_real_duplicate_completion_refused(environment):
    result = complete(
        environment, "pass"
    )

    with pytest.raises(
        module.SupervisorPersistenceError
    ):
        persist(environment)

    verify_journal(environment, result)


def test_real_completion_survives_owner_close(
    environment
):
    result = complete(
        environment, "pass"
    )

    environment.owner.close()

    assert load_completion(
        environment.root, BUILD_ID
    ) == result.completion


def test_real_exclusive_wait_ownership(environment):
    result = complete(
        environment, "pass"
    )

    assert result.publication_allowed

    with pytest.raises(ChildProcessError):
        os.waitid(
            os.P_PID,
            environment.owner.process.pid,
            os.WEXITED | os.WNOHANG | os.WNOWAIT,
        )

    verify_journal(environment, result)


def test_real_persistence_failure(
    environment, monkeypatch
):
    start(environment, "pass")
    drain(environment)

    error = OSError("Simulated journal write failure")

    monkeypatch.setattr(
        module,
        "persist_completion",
        Mock(side_effect=error),
    )

    with pytest.raises(OSError) as captured:
        persist(environment)

    assert captured.value is error
    assert environment.owner.state == "failed"

    assert load_completion(
        environment.root, BUILD_ID
    ) is None

    report = inspect_process_recovery(
        environment.root
    )

    assert report.status != "no_evidence"
    assert report.recovery_allowed is False


def test_real_verification_failure(
    environment, monkeypatch
):
    start(environment, "pass")
    drain(environment)

    monkeypatch.setattr(
        module,
        "load_completion",
        Mock(return_value=None),
    )

    with pytest.raises(
        module.SupervisorPersistenceError
    ):
        persist(environment)

    assert environment.owner.state == "failed"

    # A record may already exist despite failed verification.
    # Its existence alone does not authorize publication.
    record = load_completion(
        environment.root, BUILD_ID
    )

    assert record is not None
    assert record.status == "child_reaped"


@pytest.mark.parametrize("code", [0, 7])
def test_real_controlled_journal_archiving(
    environment, code
):
    result = complete(
        environment,
        f"raise SystemExit({code})",
    )

    verify_journal(environment, result)

    environment.owner.close()

    archive = release_completed_process(
        environment.root, BUILD_ID
    )

    assert archive.startswith(".speedy-archive-")

    report = inspect_process_recovery(
        environment.root
    )

    assert report.status == "no_evidence"
    assert not report.entries

    assert result.publication_allowed == (code == 0)
