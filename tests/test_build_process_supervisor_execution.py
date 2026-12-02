"""Controlled supervisor execution tests."""

import errno
import os
import signal

from unittest.mock import Mock, MagicMock

import pytest

from app.core import process_supervisor_execution as module


@pytest.fixture
def environment(monkeypatch):
    reader = Mock()
    reader.poll.return_value = None

    child = Mock()
    child.poll.return_value = 0

    spawn = Mock(return_value=child)

    termination = MagicMock()
    termination.__enter__.return_value = termination

    handle = Mock(return_value=termination)

    activate = Mock(return_value=True)
    discover = Mock(return_value=())

    cleanup = Mock(
        return_value=module.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=True,
        )
    )

    wait = Mock(
        side_effect=ChildProcessError(
            errno.ECHILD, "Empty"
        )
    )

    monkeypatch.setattr(
        module, "activate_supervisor_subreaper", activate
    )

    monkeypatch.setattr(
        module, "discover_supervisor_children", discover
    )

    monkeypatch.setattr(
        module, "cleanup_supervisor_children", cleanup
    )

    monkeypatch.setattr(
        module, "SupervisorChildTermination", handle
    )

    monkeypatch.setattr(
        module.subprocess, "Popen", spawn
    )

    monkeypatch.setattr(module.os, "waitid", wait)

    monkeypatch.setattr(
        module.signal,
        "getsignal",
        Mock(return_value=signal.SIG_DFL),
    )

    return {
        "reader": reader,
        "child": child,
        "spawn": spawn,
        "termination": termination,
        "handle": handle,
        "activate": activate,
        "discover": discover,
        "cleanup": cleanup,
        "wait": wait,
    }


def execute(environment, **kwargs):
    options = {
        "supervisor_pid": os.getpid(),
        "reader": environment["reader"],
        "sleep": lambda _: None,
    }

    options.update(kwargs)

    return module.execute_controlled_build(
        ["synthetic-command"],
        **options,
    )


@pytest.mark.parametrize("code", [0, 1, 7, 125, 255, -9, -15])
def test_main_child_exit(environment, code):
    environment["child"].poll.return_value = code

    result = execute(environment)

    assert result.returncode == code
    assert result.no_children_remaining is True
    assert result.stop_reason is None

    environment["cleanup"].assert_called_once()


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown", "parent_lost",
])
def test_stop_before_spawn(environment, reason):
    environment["reader"].poll.return_value = reason

    result = execute(environment)

    assert result.returncode == 125
    assert result.stop_reason == reason
    assert result.no_children_remaining is True

    environment["spawn"].assert_not_called()


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown", "parent_lost",
])
def test_running_child_stop(environment, reason):
    from itertools import chain, repeat

    environment["reader"].poll.side_effect = chain(
        [None], repeat(reason)
    )

    environment["child"].poll.side_effect = [
        None, -15,
    ]

    result = execute(environment)

    state = environment[
        "termination"
    ].apply.call_args.args[0]

    assert state.reason == reason
    assert state.termination_required is True
    assert result.stop_reason == reason
    assert result.returncode == -15


def test_timeout_and_escalation(environment):
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    environment["child"].poll.side_effect = [
        None, None, None, -9,
    ]

    result = execute(
        environment,
        timeout_seconds=1,
        grace_seconds=1,
        cleanup_seconds=5,
        poll_seconds=1,
        clock=lambda: now[0],
        sleep=sleep,
    )

    phases = [
        call.args[0].phase
        for call in environment[
            "termination"
        ].apply.call_args_list
    ]

    assert phases == [
        "running", "terminating", "escalating",
    ]

    assert result.stop_reason == "timeout"
    assert result.returncode == -9


def test_unresolved_deadline(environment):
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    environment["child"].poll.return_value = None

    with pytest.raises(
        module.SupervisorError,
        match="deadline",
    ):
        execute(
            environment,
            timeout_seconds=1,
            grace_seconds=1,
            cleanup_seconds=1,
            poll_seconds=1,
            clock=lambda: now[0],
            sleep=sleep,
        )

    environment["cleanup"].assert_not_called()


def test_descendant_evidence_preserved(environment):
    environment["cleanup"].return_value = (
        module.SupervisorCompletion(
            reaped_children=((123, -9), (456, 7)),
            no_children_remaining=True,
        )
    )

    result = execute(environment)

    assert result.reaped_children == (
        (123, -9), (456, 7),
    )


def test_unconfirmed_cleanup_refused(environment):
    environment["cleanup"].return_value = (
        module.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=False,
        )
    )

    with pytest.raises(module.SupervisorError):
        execute(environment)


def test_cleanup_failure_refused(environment):
    environment["cleanup"].side_effect = (
        RuntimeError("Cleanup failed")
    )

    with pytest.raises(RuntimeError):
        execute(environment)


def test_control_failure_triggers_cleanup(environment):
    from itertools import chain, repeat

    environment["reader"].poll.side_effect = chain(
        [None],
        repeat(RuntimeError("Channel failed")),
    )

    with pytest.raises(RuntimeError):
        execute(environment)

    environment["cleanup"].assert_called_once()


def test_handle_failure_triggers_cleanup(environment):
    environment["handle"].side_effect = (
        RuntimeError("PIDFD failed")
    )

    with pytest.raises(RuntimeError):
        execute(environment)

    environment["cleanup"].assert_called_once()


def test_existing_children_refused(environment):
    environment["discover"].return_value = (123,)

    with pytest.raises(module.SupervisorError):
        execute(environment)

    environment["spawn"].assert_not_called()


def test_empty_snapshot_not_sufficient(environment):
    environment["wait"].side_effect = None
    environment["wait"].return_value = (0, 0)

    with pytest.raises(module.SupervisorError):
        execute(environment)

    environment["spawn"].assert_not_called()


def test_subreaper_failure_refused(environment):
    environment["activate"].return_value = False

    with pytest.raises(module.SupervisorError):
        execute(environment)

    environment["spawn"].assert_not_called()


def test_foreign_supervisor_refused(environment):
    with pytest.raises(module.SupervisorError):
        execute(
            environment,
            supervisor_pid=os.getpid() + 1,
        )

    environment["spawn"].assert_not_called()


@pytest.mark.parametrize("code", [
    True, "0", 256, -65,
])
def test_invalid_exit_code(environment, code):
    environment["child"].poll.return_value = code

    with pytest.raises(module.SupervisorError):
        execute(environment)


def test_no_blocking_wait(environment):
    execute(environment)

    environment["child"].wait.assert_not_called()

    environment[
        "child"
    ].__dict__.get("communicate", Mock()).assert_not_called()


def test_spawn_descriptor_policy(environment):
    execute(environment)

    environment["spawn"].assert_called_once_with(
        ["synthetic-command"],
        stdin=module.subprocess.DEVNULL,
        close_fds=True,
        shell=False,
    )


def test_absolute_cleanup_budget(environment):
    now = [0.0]

    result = execute(
        environment,
        cleanup_seconds=5,
        clock=lambda: now[0],
    )

    options = environment["cleanup"].call_args.kwargs

    assert options["timeout_seconds"] == 5
    assert callable(options["clock"])
    assert result.no_children_remaining is True


def test_cleanup_retry_uses_remaining_budget(environment):
    now = [0.0]
    budgets = []

    def cleanup(**kwargs):
        budgets.append(kwargs["timeout_seconds"])

        if len(budgets) == 1:
            now[0] = 3
            raise RuntimeError("Initial cleanup failed")

        return module.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=True,
        )

    environment["cleanup"].side_effect = cleanup

    with pytest.raises(
        RuntimeError,
        match="Initial cleanup failed",
    ):
        execute(
            environment,
            cleanup_seconds=5,
            clock=lambda: now[0],
        )

    assert budgets == [5, 2]


def test_expired_cleanup_not_restarted(environment):
    now = [0.0]

    def cleanup(**kwargs):
        now[0] = 5
        raise RuntimeError("Initial cleanup failed")

    environment["cleanup"].side_effect = cleanup

    with pytest.raises(RuntimeError):
        execute(
            environment,
            cleanup_seconds=5,
            clock=lambda: now[0],
        )

    environment["cleanup"].assert_called_once()


@pytest.mark.parametrize("elapsed", [5, 6, 20])
def test_late_cleanup_success_refused(
    environment, elapsed
):
    now = [0.0]

    def cleanup(**kwargs):
        now[0] = elapsed

        return module.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=True,
        )

    environment["cleanup"].side_effect = cleanup

    with pytest.raises(RuntimeError, match="deadline"):
        execute(
            environment,
            cleanup_seconds=5,
            clock=lambda: now[0],
        )

    environment["cleanup"].assert_called_once()


@pytest.mark.parametrize("reason", [
    "cancelled", "shutdown", "parent_lost",
])
def test_stop_detected_during_cleanup(
    environment, reason
):
    now = [0.0]

    def cleanup(**kwargs):
        now[0] = 1
        environment["reader"].poll.return_value = reason

        kwargs["clock"]()

        return module.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=True,
        )

    environment["cleanup"].side_effect = cleanup

    result = execute(
        environment,
        cleanup_seconds=5,
        clock=lambda: now[0],
    )

    assert result.stop_reason == reason


def test_timeout_detected_during_cleanup(environment):
    now = [0.0]

    def cleanup(**kwargs):
        now[0] = 2
        kwargs["clock"]()

        return module.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=True,
        )

    environment["cleanup"].side_effect = cleanup

    result = execute(
        environment,
        timeout_seconds=1,
        cleanup_seconds=5,
        clock=lambda: now[0],
    )

    assert result.stop_reason == "timeout"


def test_initial_inspection_does_not_reap(environment):
    execute(environment)

    environment["wait"].assert_called_once_with(
        os.P_ALL,
        0,
        os.WEXITED | os.WNOHANG | os.WNOWAIT,
    )


def test_cleanup_clock_cannot_extend_deadline(environment):
    now = [0.0]

    def cleanup(**kwargs):
        for value in (1, 2, 3, 4):
            now[0] = value
            assert kwargs["clock"]() == value

        now[0] = 5
        kwargs["clock"]()

    environment["cleanup"].side_effect = cleanup

    with pytest.raises(RuntimeError, match="deadline"):
        execute(
            environment,
            cleanup_seconds=5,
            clock=lambda: now[0],
        )

    environment["cleanup"].assert_called_once()


def test_emergency_cleanup_without_channel(environment):
    from itertools import chain, repeat

    error = RuntimeError("Permanent channel failure")

    environment["reader"].poll.side_effect = chain(
        [None], repeat(error)
    )

    with pytest.raises(RuntimeError) as captured:
        execute(environment)

    assert captured.value is error

    environment["cleanup"].assert_called_once()


def test_emergency_clock_does_not_poll_channel(environment):
    from itertools import chain, repeat

    now = [0.0]
    error = RuntimeError("Channel unavailable")

    environment["reader"].poll.side_effect = chain(
        [None], repeat(error)
    )

    def cleanup(**kwargs):
        calls = environment["reader"].poll.call_count

        for value in (1, 2, 3, 4):
            now[0] = value
            assert kwargs["clock"]() == value

        assert (
            environment["reader"].poll.call_count
            == calls
        )

        return module.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=True,
        )

    environment["cleanup"].side_effect = cleanup

    with pytest.raises(RuntimeError) as captured:
        execute(
            environment,
            clock=lambda: now[0],
        )

    assert captured.value is error


def test_emergency_preserves_cleanup_deadline(environment):
    now = [0.0]
    budgets = []

    def cleanup(**kwargs):
        budgets.append(kwargs["timeout_seconds"])

        if len(budgets) == 1:
            now[0] = 3

            environment["reader"].poll.side_effect = (
                RuntimeError("Channel failed during cleanup")
            )

            kwargs["clock"]()

        return module.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=True,
        )

    environment["cleanup"].side_effect = cleanup

    with pytest.raises(
        RuntimeError,
        match="Channel failed during cleanup",
    ):
        execute(
            environment,
            clock=lambda: now[0],
            cleanup_seconds=5,
        )

    assert budgets == [5, 2]


@pytest.mark.parametrize("elapsed", [5, 6, 100])
def test_emergency_does_not_reopen_expired_budget(
    environment, elapsed
):
    now = [0.0]

    def cleanup(**kwargs):
        now[0] = elapsed

        environment["reader"].poll.side_effect = (
            RuntimeError("Channel failed")
        )

        kwargs["clock"]()

    environment["cleanup"].side_effect = cleanup

    with pytest.raises(RuntimeError):
        execute(
            environment,
            clock=lambda: now[0],
            cleanup_seconds=5,
        )

    environment["cleanup"].assert_called_once()


def test_emergency_cleanup_failure_preserves_error(
    environment
):
    from itertools import chain, repeat

    original = RuntimeError("Original channel failure")

    environment["reader"].poll.side_effect = chain(
        [None], repeat(original)
    )

    environment["cleanup"].side_effect = (
        RuntimeError("Emergency cleanup failure")
    )

    with pytest.raises(RuntimeError) as captured:
        execute(environment)

    assert captured.value is original

    assert any(
        "Emergency cleanup failed" in note
        for note in captured.value.__notes__
    )


def test_emergency_unconfirmed_completion(environment):
    from itertools import chain, repeat

    original = RuntimeError("Original channel failure")

    environment["reader"].poll.side_effect = chain(
        [None], repeat(original)
    )

    environment["cleanup"].return_value = (
        module.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=False,
        )
    )

    with pytest.raises(RuntimeError) as captured:
        execute(environment)

    assert captured.value is original

    assert any(
        "Child completion not confirmed" in note
        for note in captured.value.__notes__
    )


def test_emergency_deadline_exceeded_during_cleanup(
    environment
):
    from itertools import chain, repeat

    now = [0.0]
    original = RuntimeError("Original channel failure")

    environment["reader"].poll.side_effect = chain(
        [None], repeat(original)
    )

    def cleanup(**kwargs):
        now[0] = 5
        kwargs["clock"]()

    environment["cleanup"].side_effect = cleanup

    with pytest.raises(RuntimeError) as captured:
        execute(
            environment,
            clock=lambda: now[0],
            cleanup_seconds=5,
        )

    assert captured.value is original

    assert any(
        "deadline" in note
        for note in captured.value.__notes__
    )


def test_emergency_main_child_reaping_order(
    environment, monkeypatch
):
    calls = []
    original = RuntimeError("Control channel failed")

    environment["reader"].poll.side_effect = [
        None, original,
    ]

    child = environment["child"]
    child.pid = 12345

    def poll():
        calls.append("poll")

        if "terminate" in calls:
            return -9

        return None

    def terminate(pid):
        assert pid == child.pid
        calls.append("terminate")
        return True

    def cleanup(**kwargs):
        calls.append("descendants")

        return module.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=True,
        )

    child.poll.side_effect = poll

    monkeypatch.setattr(
        module, "terminate_owned_child", terminate
    )

    environment["cleanup"].side_effect = cleanup

    with pytest.raises(RuntimeError) as captured:
        execute(environment)

    assert captured.value is original

    assert calls == [
        "poll",
        "terminate",
        "poll",
        "descendants",
    ]


@pytest.mark.parametrize("code", [
    0, 1, 7, 125, 255, -9, -15,
])
def test_emergency_already_collected_main_child(
    environment, monkeypatch, code
):
    original = RuntimeError("Control failed")

    environment["reader"].poll.side_effect = [
        None, original,
    ]

    environment["child"].poll.return_value = code

    terminate = Mock()

    monkeypatch.setattr(
        module, "terminate_owned_child", terminate
    )

    with pytest.raises(RuntimeError) as captured:
        execute(environment)

    assert captured.value is original

    terminate.assert_not_called()
    environment["cleanup"].assert_called_once()


def test_emergency_main_termination_failure(
    environment, monkeypatch
):
    original = RuntimeError("Control failed")

    environment["reader"].poll.side_effect = [
        None, original,
    ]

    environment["child"].pid = 12345
    environment["child"].poll.return_value = None

    terminate = Mock(
        side_effect=RuntimeError("PIDFD unavailable")
    )

    monkeypatch.setattr(
        module, "terminate_owned_child", terminate
    )

    with pytest.raises(RuntimeError) as captured:
        execute(environment)

    assert captured.value is original

    terminate.assert_called_once_with(12345)
    environment["cleanup"].assert_not_called()

    assert any(
        "PIDFD unavailable" in note
        for note in original.__notes__
    )


def test_emergency_main_child_never_exits(
    environment, monkeypatch
):
    now = [0.0]
    original = RuntimeError("Control failed")

    environment["reader"].poll.side_effect = [
        None, original,
    ]

    environment["child"].pid = 12345
    environment["child"].poll.return_value = None

    terminate = Mock(return_value=True)

    monkeypatch.setattr(
        module, "terminate_owned_child", terminate
    )

    def sleep(seconds):
        now[0] += seconds

    with pytest.raises(RuntimeError) as captured:
        execute(
            environment,
            cleanup_seconds=3,
            poll_seconds=1,
            clock=lambda: now[0],
            sleep=sleep,
        )

    assert captured.value is original
    assert now[0] == 3

    terminate.assert_called_once_with(12345)
    environment["cleanup"].assert_not_called()


def test_emergency_main_and_descendants_share_budget(
    environment, monkeypatch
):
    now = [0.0]
    original = RuntimeError("Control failed")

    environment["reader"].poll.side_effect = [
        None, original,
    ]

    child = environment["child"]
    child.pid = 12345
    child.poll.side_effect = [None, None, None, -9]

    terminate = Mock(return_value=True)

    monkeypatch.setattr(
        module, "terminate_owned_child", terminate
    )

    def sleep(seconds):
        now[0] += seconds

    with pytest.raises(RuntimeError) as captured:
        execute(
            environment,
            cleanup_seconds=5,
            poll_seconds=1,
            clock=lambda: now[0],
            sleep=sleep,
        )

    assert captured.value is original
    assert now[0] == 2

    options = environment["cleanup"].call_args.kwargs

    assert options["timeout_seconds"] == 3

    terminate.assert_called_once_with(12345)


@pytest.mark.parametrize("code", [
    True, "0", 256, -65,
])
def test_emergency_invalid_main_exit_blocks_cleanup(
    environment, monkeypatch, code
):
    original = RuntimeError("Control failed")

    environment["reader"].poll.side_effect = [
        None, original,
    ]

    environment["child"].poll.return_value = code

    terminate = Mock()

    monkeypatch.setattr(
        module, "terminate_owned_child", terminate
    )

    with pytest.raises(RuntimeError) as captured:
        execute(environment)

    assert captured.value is original

    terminate.assert_not_called()
    environment["cleanup"].assert_not_called()


def test_emergency_main_poll_failure_blocks_cleanup(
    environment
):
    original = RuntimeError("Control failed")

    environment["reader"].poll.side_effect = [
        None, original,
    ]

    environment["child"].poll.side_effect = (
        RuntimeError("Main child wait failed")
    )

    with pytest.raises(RuntimeError) as captured:
        execute(environment)

    assert captured.value is original
    environment["cleanup"].assert_not_called()

    assert any(
        "Main child wait failed" in note
        for note in original.__notes__
    )


def test_emergency_main_child_no_blocking_wait(
    environment, monkeypatch
):
    original = RuntimeError("Control failed")

    environment["reader"].poll.side_effect = [
        None, original,
    ]

    child = environment["child"]
    child.pid = 12345
    child.poll.side_effect = [None, -9]

    monkeypatch.setattr(
        module,
        "terminate_owned_child",
        Mock(return_value=True),
    )

    with pytest.raises(RuntimeError) as captured:
        execute(environment)

    assert captured.value is original

    child.wait.assert_not_called()
    child.communicate.assert_not_called()
    child.kill.assert_not_called()
    child.terminate.assert_not_called()

    environment["cleanup"].assert_called_once()
