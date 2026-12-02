"""Offline protected process launch tests."""

from unittest.mock import Mock, MagicMock
from types import SimpleNamespace
import signal
import io
import subprocess
import threading

import pytest

from app.services.build_engine import runner


BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path, monkeypatch):
    events = []
    reservation = SimpleNamespace(
        owner_pid=100, build_id=BUILD_ID
    )

    registration = SimpleNamespace(
        pid=123456,
        process_group=123456,
        session_id=123456,
        start_ticks=500,
        boot_id="12345678-1234-1234-1234-123456789abc",
        pid_namespace="pid:[12345]",
    )

    handle = MagicMock()
    handle.__enter__.return_value = handle
    handle.send_group_signal.return_value = True

    handle_factory = Mock(return_value=handle)

    monkeypatch.setattr(
        runner, "ProcessHandle", handle_factory
    )

    killpg = Mock()

    monkeypatch.setattr(
        runner.os, "killpg", killpg
    )

    monitor = Mock()
    process = MagicMock()
    process.pid = 123456

    context = MagicMock()
    context.__enter__.return_value = process
    context.__exit__.side_effect = (
        lambda *args: events.append("wait")
    )

    gate = MagicMock()
    gate.__enter__.return_value = gate
    gate.child_fd = 91
    gate.wrapped_command.return_value = (
        "python", "helper", "91", "make"
    )

    gate.child_started.side_effect = (
        lambda: events.append("child_started")
    )
    gate.release.side_effect = (
        lambda: events.append("release")
    )
    gate.close.side_effect = (
        lambda: events.append("close")
    )

    def reserve(*args):
        events.append("reserve")
        return reservation

    def spawn(*args, **kwargs):
        events.append("spawn")
        return context

    def register(*args):
        events.append("register")
        return registration

    reserve_mock = Mock(side_effect=reserve)
    spawn_mock = Mock(side_effect=spawn)
    register_mock = Mock(side_effect=register)

    monkeypatch.setattr(
        runner, "reserve_process_start", reserve_mock
    )
    monkeypatch.setattr(
        runner, "register_started_process", register_mock
    )
    monkeypatch.setattr(
        runner.subprocess, "Popen", spawn_mock
    )
    monkeypatch.setattr(
        runner, "ProcessStartGate", Mock(return_value=gate)
    )

    backend = runner.BuildRunner(
        monitor, process_root=tmp_path
    )

    def simulated_output(build_id, process):
        for line in process.stdout:
            monitor.append_output(build_id, line)

    monkeypatch.setattr(
        backend,
        "_collect_protected_output",
        simulated_output,
    )

    monkeypatch.setattr(
        backend,
        "_protected_leader_exited",
        Mock(return_value=True),
    )

    from app.core.process_exit_evidence import (
        ProcessExitEvidence,
    )

    monkeypatch.setattr(
        runner,
        "observe_child_exit",
        Mock(
            side_effect=lambda pid: ProcessExitEvidence(
                pid, 0
            )
        ),
    )

    waitpid = Mock(
        side_effect=lambda pid, flags: (pid, 0)
    )

    monkeypatch.setattr(
        runner.os, "waitpid", waitpid
    )

    persistence = Mock()

    monkeypatch.setattr(
        runner, "persist_completion", persistence
    )

    process.returncode = None

    process.stdout = io.StringIO()

    def simulated_wait(*args, **kwargs):
        events.append("wait")
        process.returncode = 0
        return 0

    process.wait.side_effect = simulated_wait

    def direct_spawn(*args, **kwargs):
        events.append("spawn")

        if backend._process_root is None:
            return context

        return process

    spawn_mock.side_effect = direct_spawn

    return SimpleNamespace(
        backend=backend,
        monitor=monitor,
        process=process,
        gate=gate,
        events=events,
        root=tmp_path,
        reserve=reserve_mock,
        register=register_mock,
        spawn=spawn_mock,
        reservation=reservation,
        persistence=persistence,
        registration=registration,
        handle=handle,
        handle_factory=handle_factory,
        killpg=killpg,
    )


def open_process(env):
    return env.backend._open_build_process(
        BUILD_ID, ["make"], env.root, (42,)
    )


def test_protected_start_order(environment):
    env = environment

    with open_process(env) as (process, gate):
        assert process is env.process
        assert gate is env.gate
        assert env.events == [
            "reserve", "spawn",
            "child_started", "register",
        ]
        gate.release()

    assert env.events == [
        "reserve", "spawn", "child_started",
        "register", "release", "close", "wait",
    ]


def test_reservation_failure_prevents_spawn(environment):
    env = environment
    env.reserve.side_effect = RuntimeError("reserve failed")

    with pytest.raises(RuntimeError):
        with open_process(env):
            pytest.fail("Unexpected process")

    env.spawn.assert_not_called()
    env.register.assert_not_called()
    env.gate.release.assert_not_called()


def test_registration_failure_aborts_gate(environment):
    env = environment
    env.register.side_effect = RuntimeError("register failed")

    with pytest.raises(RuntimeError):
        with open_process(env):
            pytest.fail("Unexpected release")

    env.gate.release.assert_not_called()
    assert env.events[-2:] == ["close", "wait"]


def test_spawn_failure_never_registers(environment):
    env = environment
    env.spawn.side_effect = OSError("spawn failed")

    with pytest.raises(OSError):
        with open_process(env):
            pytest.fail("Unexpected process")

    env.register.assert_not_called()
    env.gate.release.assert_not_called()
    env.gate.__exit__.assert_called_once()


def test_registration_binding(environment):
    env = environment

    with open_process(env):
        pass

    env.reserve.assert_called_once_with(
        env.root, BUILD_ID
    )
    env.register.assert_called_once_with(
        env.root, env.reservation, env.process.pid
    )


def test_inherited_descriptors(environment):
    env = environment

    with open_process(env):
        pass

    options = env.spawn.call_args.kwargs

    assert options["pass_fds"] == (42, 91)
    assert options["shell"] is False
    assert options["start_new_session"] is True
    assert options["cwd"] == env.root


def test_wrapped_command_is_used(environment):
    env = environment

    with open_process(env):
        pass

    env.gate.wrapped_command.assert_called_once_with(
        ["make"]
    )
    assert env.spawn.call_args.args[0] == (
        "python", "helper", "91", "make"
    )


def test_exception_before_release(environment):
    env = environment

    with pytest.raises(RuntimeError):
        with open_process(env):
            raise RuntimeError("simulated error")

    env.gate.release.assert_not_called()
    assert env.events[-2:] == ["close", "wait"]


def test_legacy_path(environment):
    env = environment
    env.backend._process_root = None

    with open_process(env) as (process, gate):
        assert process is env.process
        assert gate is None

    env.reserve.assert_not_called()
    env.register.assert_not_called()

    assert env.spawn.call_args.args[0] == ["make"]


def execute(env):
    env.process.stdout = io.StringIO()
    env.process.wait.return_value = 0

    return env.backend._execute_reserved_build(
        BUILD_ID, ["make"], env.root, (), None
    )


def test_runner_releases_after_registration(environment):
    env = environment
    execute(env)

    assert env.events.index("register") < (
        env.events.index("release")
    )
    env.gate.release.assert_called_once()


def test_cancel_before_release(environment):
    env = environment
    env.backend._cancelled.add(BUILD_ID)

    execute(env)

    env.gate.release.assert_not_called()
    assert env.monitor.finish.call_args.kwargs[
        "cancelled"
    ] is True


def test_shutdown_before_release(environment):
    env = environment
    env.backend._shutting_down = True

    execute(env)

    env.gate.release.assert_not_called()
    assert env.monitor.finish.call_args.kwargs[
        "cancelled"
    ] is True


def test_registration_failure_in_runner(environment):
    env = environment
    env.register.side_effect = RuntimeError("failed")

    with pytest.raises(RuntimeError):
        execute(env)

    env.gate.release.assert_not_called()
    assert not env.backend._processes
    assert env.monitor.finish.call_args.kwargs[
        "success"
    ] is False


def test_pidfd_identity_binding(environment):
    env = environment

    with open_process(env):
        identity = env.handle_factory.call_args.args[0]

        assert identity.pid == env.registration.pid
        assert identity.parent_pid == env.reservation.owner_pid
        assert identity.start_ticks == env.registration.start_ticks
        assert identity.boot_id == env.registration.boot_id
        assert identity.pid_namespace == env.registration.pid_namespace
        assert identity.session_leader


def test_pidfd_available_before_release(environment):
    env = environment

    def release():
        assert env.backend._handles[BUILD_ID] is env.handle

    env.gate.release.side_effect = release

    execute(env)

    env.gate.release.assert_called_once()
    assert not env.backend._handles


def test_pidfd_failure_prevents_release(environment):
    env = environment

    env.handle_factory.side_effect = (
        runner.ProcessHandleError("unavailable")
    )

    with pytest.raises(runner.ProcessHandleError):
        execute(env)

    env.gate.release.assert_not_called()
    env.killpg.assert_not_called()
    assert not env.backend._handles
    assert not env.backend._processes
    assert env.events[-2:] == ["close", "wait"]


def test_pidfd_removed_after_execution(environment):
    env = environment

    execute(env)

    assert not env.backend._handles
    assert not env.backend._processes
    env.handle.__exit__.assert_called_once()


def test_pidfd_removed_after_exception(environment):
    env = environment

    with pytest.raises(RuntimeError):
        with open_process(env):
            raise RuntimeError("simulated failure")

    assert not env.backend._handles
    env.handle.__exit__.assert_called_once()


def test_cancel_uses_pidfd(environment, monkeypatch):
    env = environment

    escalation = Mock()

    monkeypatch.setattr(
        env.backend, "_schedule_escalation", escalation
    )

    with open_process(env):
        env.backend._processes[BUILD_ID] = env.process

        assert env.backend.cancel(BUILD_ID)

        env.handle.send_group_signal.assert_called_once_with(
            signal.SIGTERM
        )

        env.process.poll.assert_not_called()
        env.killpg.assert_not_called()
        escalation.assert_called_once_with(
            BUILD_ID, env.process
        )


def test_escalation_uses_pidfd(environment):
    env = environment

    with open_process(env):
        env.backend._processes[BUILD_ID] = env.process
        env.backend._cancelled.add(BUILD_ID)

        env.backend._escalate_termination(
            BUILD_ID, env.process, grace_seconds=0
        )

        env.handle.send_group_signal.assert_called_once_with(
            signal.SIGKILL
        )
        env.killpg.assert_not_called()


def test_timeout_uses_pidfd(environment):
    env = environment

    finished = threading.Event()
    timed_out = threading.Event()

    with open_process(env):
        env.backend._processes[BUILD_ID] = env.process

        env.backend._watch_timeout(
            BUILD_ID, env.process, 0,
            finished, timed_out
        )

        assert timed_out.is_set()

        env.handle.send_group_signal.assert_called_once_with(
            signal.SIGKILL
        )
        env.killpg.assert_not_called()


def test_finished_timeout_does_not_signal(environment):
    env = environment

    finished = threading.Event()
    finished.set()
    timed_out = threading.Event()

    with open_process(env):
        env.backend._processes[BUILD_ID] = env.process

        env.backend._watch_timeout(
            BUILD_ID, env.process, 0,
            finished, timed_out
        )

        assert not timed_out.is_set()
        env.handle.send_group_signal.assert_not_called()


def test_stale_process_cannot_signal(environment):
    env = environment

    with open_process(env):
        env.backend._processes[BUILD_ID] = env.process

        assert not env.backend._signal_build_process(
            BUILD_ID, object(), signal.SIGKILL
        )

        env.handle.send_group_signal.assert_not_called()
        env.killpg.assert_not_called()


def test_missing_handle_never_falls_back(environment):
    env = environment

    env.backend._processes[BUILD_ID] = env.process

    with pytest.raises(runner.ProcessHandleError):
        env.backend._signal_build_process(
            BUILD_ID, env.process, signal.SIGKILL
        )

    env.killpg.assert_not_called()


def test_pidfd_signal_error_never_falls_back(environment):
    env = environment

    with open_process(env):
        env.backend._processes[BUILD_ID] = env.process

        env.handle.send_group_signal.side_effect = (
            runner.ProcessHandleError("denied")
        )

        with pytest.raises(runner.ProcessHandleError):
            env.backend.cancel(BUILD_ID)

        env.killpg.assert_not_called()


def test_exited_process_cannot_be_cancelled(environment):
    env = environment

    with open_process(env):
        env.backend._processes[BUILD_ID] = env.process
        env.handle.send_group_signal.return_value = False

        assert not env.backend.cancel(BUILD_ID)
        env.killpg.assert_not_called()


def test_execution_error_uses_pidfd(environment):
    env = environment

    env.process.stdout = io.StringIO("simulated output")
    env.monitor.append_output.side_effect = (
        RuntimeError("log failure")
    )

    with pytest.raises(RuntimeError, match="log failure"):
        env.backend._execute_reserved_build(
            BUILD_ID, ["make"], env.root, (), None
        )

    env.handle.send_group_signal.assert_called_once_with(
        signal.SIGKILL
    )
    env.killpg.assert_not_called()
    assert not env.backend._handles
    assert not env.backend._processes


def test_legacy_signal_path_preserved(environment):
    env = environment

    env.backend._process_root = None
    env.backend._processes[BUILD_ID] = env.process

    assert env.backend._signal_build_process(
        BUILD_ID, env.process, signal.SIGTERM
    )

    env.killpg.assert_called_once_with(
        env.process.pid, signal.SIGTERM
    )
    env.handle_factory.assert_not_called()


def test_group_probe_before_release(environment):
    env = environment

    def release():
        env.handle.probe_group.assert_called_once()

    env.gate.release.side_effect = release
    execute(env)


def test_group_probe_failure_blocks_release(environment):
    env = environment

    env.handle.probe_group.side_effect = (
        runner.ProcessHandleError("unsupported")
    )

    with pytest.raises(runner.ProcessHandleError):
        execute(env)

    env.gate.release.assert_not_called()
    env.killpg.assert_not_called()


def test_reaped_process_is_not_signalled(environment):
    env = environment

    with open_process(env):
        env.backend._processes[BUILD_ID] = env.process
        env.process.wait.return_value = 0

        assert env.backend._reap_protected_process(
            BUILD_ID, env.process
        ) == 0

        assert not env.backend._signal_build_process(
            BUILD_ID, env.process, signal.SIGKILL
        )

        env.handle.send_group_signal.assert_not_called()


def test_running_child_cannot_be_reaped(environment):
    env = environment

    env.backend._protected_leader_exited.return_value = False

    with pytest.raises(runner.ProcessHandleError):
        env.backend._reap_protected_process(
            BUILD_ID, env.process
        )

    env.process.wait.assert_not_called()


def test_remaining_group_is_signalled(environment):
    env = environment

    with open_process(env):
        env.backend._processes[BUILD_ID] = env.process

        env.backend._finish_protected_group(
            BUILD_ID, env.process
        )

        env.handle.send_group_signal.assert_called_once_with(
            signal.SIGKILL
        )



def test_bounded_context_never_uses_popen_context(environment):
    env = environment

    with open_process(env):
        pass

    env.process.__enter__.assert_not_called()
    env.process.__exit__.assert_not_called()
    env.process.wait.assert_called_once_with(timeout=2.0)
    assert env.process.stdout.closed


def test_bounded_context_retains_unresolved_child(
    environment, monkeypatch
):
    from app.core.process_completion import (
        ProcessCompletionError,
    )

    env = environment

    failure = Mock(
        side_effect=ProcessCompletionError(
            "simulated termination deadline"
        )
    )

    monkeypatch.setattr(
        runner, "finish_owned_child", failure
    )

    with pytest.raises(ProcessCompletionError):
        with open_process(env):
            pass

    assert (
        env.backend._unresolved_children[BUILD_ID]
        is env.process
    )
    assert BUILD_ID in env.backend.process_signal_failures()
    env.process.wait.assert_not_called()
    env.killpg.assert_not_called()
    env.gate.release.assert_not_called()


def test_bounded_context_wait_timeout_requires_recovery(
    environment
):
    env = environment

    env.process.wait.side_effect = subprocess.TimeoutExpired(
        "simulated", 2.0
    )

    with pytest.raises(subprocess.TimeoutExpired):
        with open_process(env):
            pass

    assert (
        env.backend._unresolved_children[BUILD_ID]
        is env.process
    )
    assert BUILD_ID in env.backend.process_signal_failures()
    assert env.process.stdout.closed
    env.killpg.assert_not_called()


def test_bounded_context_does_not_reap_twice(environment):
    env = environment

    execute(env)

    env.process.wait.assert_not_called()
    runner.os.waitpid.assert_called_once_with(
        env.process.pid, runner.os.WNOHANG
    )
    assert env.process.returncode == 0
    assert env.process.stdout.closed
    assert not env.backend._unresolved_children
    assert not env.backend.process_signal_failures()



def test_runner_persists_child_completion(environment):
    env = environment
    execute(env)

    env.persistence.assert_called_once_with(
        env.root,
        env.reservation,
        env.registration,
        status="child_reaped",
        returncode=0,
    )
    env.process.wait.assert_not_called()
    runner.os.waitpid.assert_called_once_with(
        env.process.pid, runner.os.WNOHANG
    )


def test_runner_persists_unresolved_cleanup(
    environment, monkeypatch
):
    env = environment

    monkeypatch.setattr(
        runner,
        "finish_owned_child",
        Mock(side_effect=RuntimeError("cleanup failed")),
    )

    with pytest.raises(RuntimeError, match="cleanup failed"):
        with open_process(env):
            pass

    env.persistence.assert_called_once_with(
        env.root,
        env.reservation,
        env.registration,
        status="unresolved",
        returncode=None,
    )

    assert BUILD_ID in env.backend.process_signal_failures()


def test_runner_persistence_failure_blocks_recovery(environment):
    env = environment
    env.persistence.side_effect = OSError("storage failed")

    with pytest.raises(OSError, match="storage failed"):
        execute(env)

    assert BUILD_ID in env.backend.process_signal_failures()
    assert env.backend.shutdown(timeout_seconds=0.01) > 0


def test_registration_failure_persists_unresolved(environment):
    env = environment
    env.register.side_effect = RuntimeError("registration failed")

    with pytest.raises(RuntimeError, match="registration failed"):
        execute(env)

    env.persistence.assert_called_once_with(
        env.root,
        env.reservation,
        None,
        status="unresolved",
        returncode=None,
    )
    env.gate.release.assert_not_called()


def test_cleanup_preserves_original_error(
    environment, monkeypatch
):
    env = environment

    monkeypatch.setattr(
        runner,
        "finish_owned_child",
        Mock(side_effect=RuntimeError("cleanup failed")),
    )

    with pytest.raises(ValueError, match="original failure") as error:
        with open_process(env):
            raise ValueError("original failure")

    assert any(
        "cleanup failed" in note
        for note in error.value.__notes__
    )

    assert BUILD_ID in env.backend.process_signal_failures()


def test_legacy_does_not_persist_completion(environment):
    env = environment
    env.backend._process_root = None

    with open_process(env):
        pass

    env.persistence.assert_not_called()


def test_spawn_failure_persists_unresolved(environment):
    env = environment
    env.spawn.side_effect = OSError("spawn failed")

    with pytest.raises(OSError, match="spawn failed"):
        with open_process(env):
            pass

    env.persistence.assert_called_once_with(
        env.root,
        env.reservation,
        None,
        status="unresolved",
        returncode=None,
    )


# Direct child exit evidence integration tests.

def test_exit_evidence_observed_before_wait(environment):
    env = environment

    def observe(pid):
        env.process.wait.assert_not_called()
        runner.os.waitpid.assert_not_called()
        from app.core.process_exit_evidence import (
            ProcessExitEvidence,
        )
        return ProcessExitEvidence(pid, 0)

    runner.observe_child_exit.side_effect = observe

    execute(env)

    runner.observe_child_exit.assert_called_once_with(
        env.process.pid
    )
    env.process.wait.assert_not_called()
    runner.os.waitpid.assert_called_once_with(
        env.process.pid, runner.os.WNOHANG
    )

    assert env.persistence.call_args.kwargs == {
        "status": "child_reaped",
        "returncode": 0,
    }

    assert not env.backend._confirmed_child_exits


def test_missing_exit_evidence_requires_recovery(environment):
    from app.core.process_exit_evidence import (
        ProcessExitEvidenceError,
    )

    env = environment

    runner.observe_child_exit.side_effect = (
        ProcessExitEvidenceError("Missing evidence")
    )

    with pytest.raises(ProcessExitEvidenceError):
        execute(env)

    assert BUILD_ID in env.backend.process_signal_failures()

    assert env.persistence.call_args.kwargs == {
        "status": "unresolved",
        "returncode": None,
    }


def test_exit_code_mismatch_requires_recovery(environment):
    from app.core.process_exit_evidence import (
        ProcessExitEvidence,
        ProcessExitEvidenceError,
    )

    env = environment

    runner.observe_child_exit.side_effect = (
        lambda pid: ProcessExitEvidence(pid, 7)
    )

    with pytest.raises(ProcessExitEvidenceError):
        execute(env)

    assert BUILD_ID in env.backend.process_signal_failures()

    assert env.persistence.call_args.kwargs == {
        "status": "unresolved",
        "returncode": None,
    }

    assert not env.backend._confirmed_child_exits


def test_nonzero_exit_with_matching_evidence(environment):
    from app.core.process_exit_evidence import (
        ProcessExitEvidence,
    )

    env = environment

    runner.observe_child_exit.side_effect = (
        lambda pid: ProcessExitEvidence(pid, 7)
    )

    runner.os.waitpid.side_effect = (
        lambda pid, flags: (pid, 7 << 8)
    )

    execute(env)

    assert env.persistence.call_args.kwargs == {
        "status": "child_reaped",
        "returncode": 7,
    }

    assert not env.backend.process_signal_failures()


def test_returncode_without_evidence_is_unresolved(environment):
    env = environment

    env.process.returncode = 0

    env.backend._persist_child_outcome(
        env.reservation,
        env.registration,
        env.process,
        unresolved=False,
    )

    assert env.persistence.call_args.kwargs == {
        "status": "unresolved",
        "returncode": None,
    }

    assert BUILD_ID in env.backend.process_signal_failures()



@pytest.mark.parametrize(
    "failure",
    ["missing_child", "not_reaped"],
)
def test_actual_wait_failure_requires_recovery(
    environment, failure
):
    from app.core.process_exit_evidence import (
        ProcessExitEvidenceError,
    )

    env = environment

    if failure == "missing_child":
        runner.os.waitpid.side_effect = (
            ChildProcessError("Child status unavailable")
        )
    else:
        runner.os.waitpid.side_effect = (
            lambda pid, flags: (0, 0)
        )

    with pytest.raises(ProcessExitEvidenceError):
        execute(env)

    assert BUILD_ID in env.backend.process_signal_failures()

    assert env.persistence.call_args.kwargs == {
        "status": "unresolved",
        "returncode": None,
    }

    assert not env.backend._confirmed_child_exits


def test_signal_exit_with_actual_wait_status(environment):
    from app.core.process_exit_evidence import (
        ProcessExitEvidence,
    )

    env = environment

    runner.observe_child_exit.side_effect = (
        lambda pid: ProcessExitEvidence(pid, -15)
    )

    runner.os.waitpid.side_effect = (
        lambda pid, flags: (pid, 15)
    )

    execute(env)

    assert env.process.returncode == -15

    assert env.persistence.call_args.kwargs == {
        "status": "child_reaped",
        "returncode": -15,
    }

    env.process.wait.assert_not_called()

    assert not env.backend.process_signal_failures()


def test_wrong_observed_pid_cannot_be_reaped(environment):
    from app.core.process_exit_evidence import (
        ProcessExitEvidence,
    )

    env = environment

    runner.observe_child_exit.side_effect = (
        lambda pid: ProcessExitEvidence(pid + 1, 0)
    )

    with pytest.raises(runner.ProcessHandleError):
        execute(env)

    runner.os.waitpid.assert_not_called()

    assert env.persistence.call_args.kwargs == {
        "status": "unresolved",
        "returncode": None,
    }

    assert BUILD_ID in env.backend.process_signal_failures()
