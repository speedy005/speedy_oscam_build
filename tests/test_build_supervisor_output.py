"""Supervisor output and exclusive wait ownership tests."""

import os
import sys
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import process_supervisor_output as module
from app.core.instance_lock import runtime_instance_lock
from app.core.process_reservation import reserve_process_start
from app.core.process_supervisor_start import ProtectedSupervisorStart
from app.core.process_supervisor_finalization import finalize_supervisor


PID = 12345


@pytest.fixture
def environment(monkeypatch):
    process = SimpleNamespace(
        pid=PID,
        returncode=None,
        poll=Mock(),
        wait=Mock(),
        communicate=Mock(),
        kill=Mock(),
        terminate=Mock(),
    )

    handle = SimpleNamespace(
        closed=False,
        send_signal=Mock(),
        send_group_signal=Mock(),
    )

    owner = SimpleNamespace(
        _lock=RLock(),
        state="released",
        process=process,
        handle=handle,
        registered=SimpleNamespace(
            registration=SimpleNamespace(pid=PID),
            identity=SimpleNamespace(pid=PID),
        ),
    )

    waitid = Mock(
        return_value=SimpleNamespace(si_pid=PID)
    )

    collector = Mock()

    monkeypatch.setattr(
        module.os, "waitid", waitid
    )

    monkeypatch.setattr(
        module, "collect_process_output", collector
    )

    return SimpleNamespace(
        owner=owner,
        process=process,
        handle=handle,
        waitid=waitid,
        collector=collector,
        append=Mock(),
    )


def collect(environment, **kwargs):
    return module.collect_supervisor_output(
        environment.owner,
        environment.append,
        **kwargs,
    )


def test_nonconsuming_exit_observation(environment):
    assert module.supervisor_exited(
        environment.process
    )

    environment.waitid.assert_called_once_with(
        os.P_PID,
        PID,
        os.WEXITED | os.WNOHANG | os.WNOWAIT,
    )


def test_running_supervisor(environment):
    environment.waitid.return_value = None

    assert not module.supervisor_exited(
        environment.process
    )


@pytest.mark.parametrize("pid", [
    None, True, 0, -1, "12345",
])
def test_invalid_pid(environment, pid):
    environment.process.pid = pid

    with pytest.raises(module.ProcessOutputError):
        module.supervisor_exited(
            environment.process
        )

    environment.waitid.assert_not_called()


def test_current_process_refused(environment):
    environment.process.pid = os.getpid()

    with pytest.raises(module.ProcessOutputError):
        module.supervisor_exited(
            environment.process
        )


def test_wrong_wait_identity(environment):
    environment.waitid.return_value.si_pid += 1

    with pytest.raises(module.ProcessOutputError):
        module.supervisor_exited(
            environment.process
        )


@pytest.mark.parametrize("code", [
    0, 1, -9, -15,
])
def test_already_reaped(environment, code):
    environment.process.returncode = code

    with pytest.raises(module.ProcessOutputError):
        collect(environment)

    environment.collector.assert_not_called()


@pytest.mark.parametrize("state", [
    "new", "preparing", "registered",
    "aborted", "failed", "completed", "closed",
])
def test_invalid_owner_state(environment, state):
    environment.owner.state = state

    with pytest.raises(module.ProcessOutputError):
        collect(environment)

    environment.collector.assert_not_called()


@pytest.mark.parametrize("attribute", [
    "process", "registered", "handle",
])
def test_missing_resources(environment, attribute):
    setattr(environment.owner, attribute, None)

    with pytest.raises(module.ProcessOutputError):
        collect(environment)

    environment.collector.assert_not_called()


def test_closed_handle(environment):
    environment.handle.closed = True

    with pytest.raises(module.ProcessOutputError):
        collect(environment)


def test_registration_mismatch(environment):
    environment.owner.registered.registration.pid += 1

    with pytest.raises(module.ProcessOutputError):
        collect(environment)


def test_identity_mismatch(environment):
    environment.owner.registered.identity.pid += 1

    with pytest.raises(module.ProcessOutputError):
        collect(environment)


def test_no_signal_or_reaping(environment):
    def drain(process, append, observe, on_exit, **kwargs):
        assert observe()
        on_exit()
        append("example\n")

    environment.collector.side_effect = drain

    collect(environment)

    environment.append.assert_called_once_with(
        "example\n"
    )

    for operation in (
        environment.process.poll,
        environment.process.wait,
        environment.process.communicate,
        environment.process.kill,
        environment.process.terminate,
        environment.handle.send_signal,
        environment.handle.send_group_signal,
    ):
        operation.assert_not_called()

    assert environment.process.returncode is None


def test_abort_callback_forwarded(environment):
    abort = Mock(return_value=False)

    collect(
        environment,
        abort_requested=abort,
        drain_seconds=1.5,
    )

    options = environment.collector.call_args.kwargs

    assert options["abort_requested"] is abort
    assert options["drain_seconds"] == 1.5


def test_external_reaping_failure(environment):
    environment.waitid.side_effect = ChildProcessError()

    with pytest.raises(ChildProcessError):
        collect(environment)


def test_collection_failure_preserved(environment):
    error = RuntimeError("Output failed")

    environment.collector.side_effect = error

    with pytest.raises(RuntimeError) as captured:
        collect(environment)

    assert captured.value is error


def test_ownership_change_detected(environment):
    def drain(*args, **kwargs):
        environment.owner.state = "failed"

    environment.collector.side_effect = drain

    with pytest.raises(module.ProcessOutputError):
        collect(environment)


def test_premature_collection_return_refused(environment):
    environment.waitid.return_value = None

    with pytest.raises(module.ProcessOutputError):
        collect(environment)


@pytest.mark.parametrize("source,expected,code", [
    (
        "print('READY')",
        "READY\n",
        0,
    ),
    (
        "print('one'); print('two')",
        "one\ntwo\n",
        0,
    ),
    (
        "print('partial', end='')",
        "partial",
        0,
    ),
    (
        "print('failed'); raise SystemExit(7)",
        "failed\n",
        7,
    ),
    (
        "import sys; sys.stdout.write('x' * 200000)",
        "x" * 200000,
        0,
    ),
    (
        "print('Grüße aus WSL')",
        "Grüße aus WSL\n",
        0,
    ),
])
def test_real_supervisor_output(
    tmp_path, source, expected, code
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with runtime_instance_lock(
        tmp_path / "runtime"
    ) as root:
        reservation = reserve_process_start(
            root, "a" * 32
        )

        owner = ProtectedSupervisorStart()
        output = []

        try:
            owner.prepare(
                root,
                reservation,
                [
                    sys.executable,
                    "-I", "-S", "-c", source,
                ],
                workdir=workspace,
                timeout_seconds=5,
                grace_seconds=0.3,
                cleanup_seconds=3,
            )

            owner.release()

            module.collect_supervisor_output(
                owner, output.append
            )

            assert "".join(output) == expected

            # Output collection must not reap the supervisor.
            assert owner.process.returncode is None

            result = finalize_supervisor(owner)

            assert result.report.returncode == code
            assert result.publication_allowed == (code == 0)

            with pytest.raises(ChildProcessError):
                os.waitid(
                    os.P_PID,
                    owner.process.pid,
                    os.WEXITED | os.WNOHANG | os.WNOWAIT,
                )

        finally:
            owner.close()

            if owner.process is not None:
                owner.process.communicate(timeout=12)
