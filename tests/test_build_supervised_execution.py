"""Integration tests for the supervised build execution path."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.instance_lock import runtime_instance_lock
from app.core.process_completion_record import load_completion
from app.core.process_recovery import inspect_process_recovery
from app.services.build_engine.runner import BuildRunner
from app.services.build_engine import supervised_execution as module


BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with runtime_instance_lock(
        tmp_path / "runtime"
    ) as root:
        monitor = Mock()

        monitor.finish.side_effect = (
            lambda build_id, **kwargs: kwargs
        )

        runner = BuildRunner(
            monitor,
            process_root=root,
        )

        runner._starting.add(BUILD_ID)

        yield SimpleNamespace(
            root=root,
            workspace=workspace,
            monitor=monitor,
            runner=runner,
        )


def execute(env, source="pass", *, timeout=5):
    return module.execute_supervised_build(
        env.runner,
        BUILD_ID,
        [
            sys.executable,
            "-I", "-S", "-c", source,
        ],
        env.workspace,
        (),
        timeout,
    )


def test_successful_supervised_build(environment):
    result = execute(
        environment,
        "print('SUCCESS')",
    )

    assert result["success"] is True
    assert result["cancelled"] is False

    environment.monitor.append_output.assert_called_once_with(
        BUILD_ID, "SUCCESS\n"
    )

    assert not environment.runner._supervisors
    assert not environment.runner._signal_failures

    record = load_completion(
        environment.root, BUILD_ID
    )

    assert record.status == "child_reaped"
    assert record.returncode == 0
    assert record.descendants_verified is False


@pytest.mark.parametrize("code", [
    1, 7, 125, 255,
])
def test_failed_build_not_successful(
    environment, code
):
    result = execute(
        environment,
        f"raise SystemExit({code})",
    )

    assert result["success"] is False
    assert result["cancelled"] is False
    assert str(code) in result["message"]

    assert not environment.runner._supervisors
    assert not environment.runner._signal_failures

    record = load_completion(
        environment.root, BUILD_ID
    )

    assert record.status == "child_reaped"
    assert record.returncode == 0


def test_supervised_timeout(environment):
    result = execute(
        environment,
        "import time; time.sleep(8)",
        timeout=0.5,
    )

    assert result["success"] is False
    assert result["cancelled"] is False
    assert "timed out" in result["message"]

    assert not environment.runner._supervisors


def test_cancelled_before_start(environment):
    environment.runner._cancelled.add(BUILD_ID)

    result = execute(environment)

    assert result["success"] is False
    assert result["cancelled"] is True

    assert not environment.runner._supervisors
    assert not environment.runner._cancelled

    assert inspect_process_recovery(
        environment.root
    ).status == "no_evidence"


def test_shutdown_before_start(environment):
    environment.runner._shutting_down = True

    result = execute(environment)

    assert result["success"] is False
    assert result["cancelled"] is True

    assert inspect_process_recovery(
        environment.root
    ).status == "no_evidence"


def test_no_legacy_signal_path(
    environment, monkeypatch
):
    forbidden = Mock(
        side_effect=AssertionError(
            "Legacy process signalling forbidden."
        )
    )

    monkeypatch.setattr(
        environment.runner,
        "_signal_build_process",
        forbidden,
    )

    monkeypatch.setattr(
        environment.runner,
        "_schedule_escalation",
        forbidden,
    )

    monkeypatch.setattr(
        environment.runner,
        "_watch_timeout",
        forbidden,
    )

    assert execute(environment)["success"]

    forbidden.assert_not_called()


def test_persistence_precedes_success(
    environment, monkeypatch
):
    original = module.finalize_and_persist_supervisor
    events = []

    def persist(*args):
        result = original(*args)
        events.append("persisted")
        return result

    def finish(build_id, **kwargs):
        events.append("finished")
        return kwargs

    monkeypatch.setattr(
        module,
        "finalize_and_persist_supervisor",
        persist,
    )

    environment.monitor.finish.side_effect = finish

    assert execute(environment)["success"]

    assert events == ["persisted", "finished"]


def test_persistence_failure_blocks_success(
    environment, monkeypatch
):
    original = module.finalize_and_persist_supervisor

    def fail_after_finalize(*args):
        original(*args)
        raise OSError("Simulated persistence failure")

    monkeypatch.setattr(
        module,
        "finalize_and_persist_supervisor",
        fail_after_finalize,
    )

    with pytest.raises(OSError):
        execute(environment)

    assert BUILD_ID in (
        environment.runner.process_signal_failures()
    )

    assert BUILD_ID in environment.runner._supervisors

    assert (
        environment.monitor.finish.call_args
        .kwargs["success"] is False
    )


def test_completed_journal_not_automatically_removed(
    environment
):
    assert execute(environment)["success"]

    report = inspect_process_recovery(
        environment.root
    )

    assert report.status == "children_reaped"
    assert len(report.entries) == 1


def test_second_execution_blocked_by_existing_journal(
    environment
):
    assert execute(environment)["success"]

    with pytest.raises(Exception):
        execute(environment)

    assert BUILD_ID in (
        environment.runner.process_signal_failures()
    )


def test_output_failure_collects_supervisor(
    environment, monkeypatch
):
    import os

    error = RuntimeError("Output collection failed")

    monkeypatch.setattr(
        module,
        "collect_supervisor_output",
        Mock(side_effect=error),
    )

    with pytest.raises(RuntimeError) as captured:
        execute(
            environment,
            "import time; time.sleep(8)",
        )

    assert captured.value is error

    owner = environment.runner._supervisors[
        BUILD_ID
    ]

    assert owner.process.returncode is not None

    with pytest.raises(ChildProcessError):
        os.waitid(
            os.P_PID,
            owner.process.pid,
            os.WEXITED | os.WNOHANG | os.WNOWAIT,
        )

    assert BUILD_ID not in (
        environment.runner._unresolved_children
    )

    assert BUILD_ID in (
        environment.runner.process_signal_failures()
    )

    assert load_completion(
        environment.root, BUILD_ID
    ) is None

    assert (
        environment.monitor.finish.call_args
        .kwargs["success"] is False
    )


def test_emergency_collection_failure_preserves_lockout(
    environment, monkeypatch
):
    from app.core.process_supervisor_emergency import (
        collect_emergency_supervisor,
    )

    original_error = RuntimeError(
        "Output collection failed"
    )

    cleanup_error = RuntimeError(
        "Emergency collection failed"
    )

    monkeypatch.setattr(
        module,
        "collect_supervisor_output",
        Mock(side_effect=original_error),
    )

    monkeypatch.setattr(
        module,
        "collect_emergency_supervisor",
        Mock(side_effect=cleanup_error),
    )

    try:
        with pytest.raises(RuntimeError) as captured:
            execute(
                environment,
                "import time; time.sleep(8)",
            )

        assert captured.value is original_error

        assert any(
            "Emergency collection failed" in note
            for note in captured.value.__notes__
        )

        assert BUILD_ID in (
            environment.runner._unresolved_children
        )

        assert BUILD_ID in (
            environment.runner.process_signal_failures()
        )

        assert BUILD_ID in environment.runner._supervisors

    finally:
        owner = environment.runner._supervisors.get(
            BUILD_ID
        )

        if (
            owner is not None
            and owner.process is not None
            and owner.process.returncode is None
        ):
            collect_emergency_supervisor(owner)


def test_reaped_supervisor_not_collected_again(
    environment, monkeypatch
):
    original = module.finalize_and_persist_supervisor

    def fail_after_finalize(*args):
        original(*args)
        raise OSError("Verification failed")

    emergency = Mock()

    monkeypatch.setattr(
        module,
        "finalize_and_persist_supervisor",
        fail_after_finalize,
    )

    monkeypatch.setattr(
        module,
        "collect_emergency_supervisor",
        emergency,
    )

    with pytest.raises(OSError):
        execute(environment)

    emergency.assert_not_called()

    assert BUILD_ID in (
        environment.runner.process_signal_failures()
    )

    assert BUILD_ID not in (
        environment.runner._unresolved_children
    )
