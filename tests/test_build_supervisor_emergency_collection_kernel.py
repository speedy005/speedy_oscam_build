"""Real emergency collection of protected supervisors."""

import os
import sys
from types import SimpleNamespace

import pytest

from app.core.instance_lock import runtime_instance_lock
from app.core.process_reservation import reserve_process_start
from app.core.process_recovery import inspect_process_recovery
from app.core.process_completion_record import load_completion
from app.core.process_supervisor_start import (
    ProtectedSupervisorStart,
)
from app.core.process_supervisor_emergency import (
    collect_emergency_supervisor,
    SupervisorEmergencyError,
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
            yield SimpleNamespace(
                root=root,
                reservation=reservation,
                owner=owner,
                workspace=workspace,
            )

        finally:
            owner.close()

            if owner.process is not None:
                owner.process.communicate(timeout=15)


def prepare(env, source):
    env.owner.prepare(
        env.root,
        env.reservation,
        [
            sys.executable,
            "-I", "-S", "-c", source,
        ],
        workdir=env.workspace,
        timeout_seconds=5,
        grace_seconds=0.3,
        cleanup_seconds=3,
    )


def verify_collected(env, result):
    process = env.owner.process

    assert result.pid == process.pid
    assert result.returncode == process.returncode
    assert env.owner.state == "closed"

    with pytest.raises(ChildProcessError):
        os.waitid(
            os.P_PID,
            process.pid,
            os.WEXITED | os.WNOHANG | os.WNOWAIT,
        )

    assert load_completion(
        env.root, BUILD_ID
    ) is None

    report = inspect_process_recovery(
        env.root
    )

    assert report.status != "no_evidence"
    assert report.recovery_allowed is False


def test_unreleased_supervisor_collected(environment):
    marker = environment.workspace / "unexpected-start"

    prepare(
        environment,
        f"open({str(marker)!r}, 'w').close()",
    )

    result = collect_emergency_supervisor(
        environment.owner
    )

    verify_collected(environment, result)

    assert not marker.exists()


@pytest.mark.parametrize("source", [
    "pass",
    "raise SystemExit(7)",
    "import time; time.sleep(8)",
    "print('READY'); import time; time.sleep(8)",
    (
        "import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "time.sleep(8)"
    ),
])
def test_released_supervisor_collected(
    environment, source
):
    prepare(environment, source)
    environment.owner.release()

    result = collect_emergency_supervisor(
        environment.owner
    )

    verify_collected(environment, result)


def test_running_build_parent_loss(environment):
    prepare(
        environment,
        "import time; "
        "print('READY', flush=True); "
        "time.sleep(8)",
    )

    environment.owner.release()

    assert (
        environment.owner.process.stdout.readline()
        == "READY\n"
    )

    result = collect_emergency_supervisor(
        environment.owner
    )

    verify_collected(environment, result)


def test_duplicate_emergency_collection(environment):
    prepare(environment, "pass")
    environment.owner.release()

    result = collect_emergency_supervisor(
        environment.owner
    )

    verify_collected(environment, result)

    with pytest.raises(SupervisorEmergencyError):
        collect_emergency_supervisor(
            environment.owner
        )


def test_emergency_collection_preserves_journal(
    environment
):
    prepare(environment, "pass")

    before = {
        path.name: path.read_bytes()
        for path in environment.root.glob(
            ".speedy-process-*"
        )
    }

    assert before

    environment.owner.release()

    result = collect_emergency_supervisor(
        environment.owner
    )

    verify_collected(environment, result)

    after = {
        path.name: path.read_bytes()
        for path in environment.root.glob(
            ".speedy-process-*"
        )
    }

    assert before == after


def test_no_process_created(environment):
    assert collect_emergency_supervisor(
        environment.owner
    ) is None
