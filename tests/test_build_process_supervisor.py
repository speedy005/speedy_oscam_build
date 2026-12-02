"""Offline supervisor lifecycle tests."""

import os
from unittest.mock import Mock

import pytest

from app.core import process_supervisor as module


@pytest.fixture
def environment(monkeypatch):
    activation = Mock(return_value=True)

    completion = Mock(
        return_value=module.SupervisorCompletion(
            reaped_children=((123, 0),),
            no_children_remaining=True,
        )
    )

    execute = Mock(return_value=0)

    monkeypatch.setattr(
        module,
        "activate_supervisor_subreaper",
        activation,
    )

    monkeypatch.setattr(
        module,
        "await_supervisor_children",
        completion,
    )

    def run(**options):
        arguments = dict(
            supervisor_pid=os.getpid(),
            execute=execute,
        )

        arguments.update(options)

        return module.supervise_build(**arguments)

    return run, activation, execute, completion


@pytest.mark.parametrize("code", [0, 1, 7, 125, 255, -9, -15])
def test_completed_build(environment, code):
    run, activation, execute, completion = environment

    execute.return_value = code

    result = run()

    assert result.returncode == code
    assert result.no_children_remaining is True
    assert result.reaped_children == ((123, 0),)

    activation.assert_called_once_with(
        supervisor_pid=os.getpid()
    )

    execute.assert_called_once_with()

    completion.assert_called_once_with(
        supervisor_pid=os.getpid(),
        timeout_seconds=5.0,
    )


def test_lifecycle_order(environment):
    run, activation, execute, completion = environment

    events = []

    def activate(**options):
        events.append("activate")
        return True

    def build():
        events.append("execute")
        return 0

    def collect(**options):
        events.append("collect")

        return module.SupervisorCompletion(
            reaped_children=(),
            no_children_remaining=True,
        )

    activation.side_effect = activate
    execute.side_effect = build
    completion.side_effect = collect

    run()

    assert events == [
        "activate", "execute", "collect"
    ]


def test_activation_failure_blocks_build(environment):
    run, activation, execute, completion = environment

    activation.return_value = False

    with pytest.raises(module.SupervisorError):
        run()

    execute.assert_not_called()
    completion.assert_not_called()


def test_activation_exception_blocks_build(environment):
    run, activation, execute, completion = environment

    activation.side_effect = RuntimeError("Denied")

    with pytest.raises(RuntimeError, match="Denied"):
        run()

    execute.assert_not_called()
    completion.assert_not_called()


@pytest.mark.parametrize("value", [
    None, True, "0", 256, -65,
])
def test_invalid_exit_code(environment, value):
    run, _, execute, completion = environment

    execute.return_value = value

    with pytest.raises(module.SupervisorError):
        run()

    completion.assert_called_once()


def test_build_exception_collects_children(environment):
    run, _, execute, completion = environment

    execute.side_effect = RuntimeError("Build failed")

    with pytest.raises(RuntimeError, match="Build failed"):
        run()

    completion.assert_called_once()


def test_interrupt_collects_children(environment):
    run, _, execute, completion = environment

    execute.side_effect = KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        run()

    completion.assert_called_once()


def test_cleanup_failure_preserves_original(environment):
    run, _, execute, completion = environment

    execute.side_effect = RuntimeError("Build failed")
    completion.side_effect = RuntimeError("Cleanup failed")

    with pytest.raises(RuntimeError) as captured:
        run()

    assert str(captured.value) == "Build failed"
    assert any(
        "Cleanup failed" in note
        for note in captured.value.__notes__
    )


def test_incomplete_children_block_result(environment):
    run, _, _, completion = environment

    completion.return_value = module.SupervisorCompletion(
        reaped_children=(),
        no_children_remaining=False,
    )

    with pytest.raises(module.SupervisorError):
        run()


def test_invalid_completion_blocks_result(environment):
    run, _, _, completion = environment

    completion.return_value = None

    with pytest.raises(module.SupervisorError):
        run()


def test_completion_exception_blocks_result(environment):
    run, _, _, completion = environment

    completion.side_effect = RuntimeError("Timeout")

    with pytest.raises(RuntimeError, match="Timeout"):
        run()


def test_foreign_identity_refused(environment):
    run, activation, execute, completion = environment

    with pytest.raises(module.SupervisorError):
        run(supervisor_pid=os.getpid() + 1)

    activation.assert_not_called()
    execute.assert_not_called()
    completion.assert_not_called()


def test_invalid_callback_refused(environment):
    run, activation, _, completion = environment

    with pytest.raises(TypeError):
        run(execute=None)

    activation.assert_not_called()
    completion.assert_not_called()


@pytest.mark.parametrize("value", [
    0, -1, True, float("inf"), float("nan"),
])
def test_invalid_timeout_refused(environment, value):
    run, activation, execute, completion = environment

    with pytest.raises(ValueError):
        run(completion_timeout=value)

    activation.assert_not_called()
    execute.assert_not_called()
    completion.assert_not_called()


def test_custom_completion_timeout(environment):
    run, _, _, completion = environment

    run(completion_timeout=2.5)

    completion.assert_called_once_with(
        supervisor_pid=os.getpid(),
        timeout_seconds=2.5,
    )
