"""Production supervisor selection and execution tests."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.instance_lock import runtime_instance_lock
from app.core.process_completion_record import load_completion
from app.core.process_recovery import inspect_process_recovery
from app.core.process_session_guard import ProcessSessionError
from app.services.build_engine.runner import BuildRunner
from app.services.build_engine.coordinator import BuildCoordinator


BUILD_ID = "a" * 32
OTHER_ID = "b" * 32


@pytest.fixture
def environment(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with runtime_instance_lock(
        tmp_path / "runtime"
    ) as root:
        monitor = Mock()

        monitor.get_session.return_value = {
            "status": "running",
        }

        monitor.finish.side_effect = (
            lambda build_id, **kwargs: kwargs
        )

        runner = BuildRunner(
            monitor,
            process_root=root,
            supervised=True,
        )

        yield SimpleNamespace(
            root=root,
            workspace=workspace,
            monitor=monitor,
            runner=runner,
        )


def run(env, source="pass", *, timeout=5):
    return env.runner.run(
        BUILD_ID,
        [
            sys.executable,
            "-I", "-S", "-c", source,
        ],
        env.workspace,
        timeout_seconds=timeout,
    )


def test_supervised_mode_requires_runtime():
    with pytest.raises(ValueError):
        BuildRunner(
            Mock(),
            supervised=True,
        )


@pytest.mark.parametrize("value", [
    None, 0, 1, "true", object(),
])
def test_invalid_supervisor_mode(value):
    with pytest.raises(TypeError):
        BuildRunner(
            Mock(),
            supervised=value,
        )


def test_legacy_constructor_unchanged():
    runner = BuildRunner(Mock())

    assert runner._supervised is False


def test_protected_compatibility_constructor(tmp_path):
    runner = BuildRunner(
        Mock(),
        process_root=tmp_path,
    )

    assert runner._supervised is False


def test_coordinator_selects_supervisor(tmp_path):
    coordinator = BuildCoordinator(
        Mock(),
        process_root=tmp_path,
        supervised=True,
    )

    assert coordinator.runner._supervised is True
    assert coordinator.runner._process_root == tmp_path


def test_coordinator_requires_runtime():
    with pytest.raises(ValueError):
        BuildCoordinator(
            Mock(),
            supervised=True,
        )


def test_public_runner_uses_supervisor(
    environment, monkeypatch
):
    legacy = Mock(
        side_effect=AssertionError(
            "Legacy execution forbidden."
        )
    )

    monkeypatch.setattr(
        environment.runner,
        "_execute_reserved_build",
        legacy,
    )

    result = run(
        environment,
        "print('SUPERVISED')",
    )

    assert result["success"] is True

    legacy.assert_not_called()

    environment.monitor.append_output.assert_called_once_with(
        BUILD_ID, "SUPERVISED\n"
    )

    record = load_completion(
        environment.root, BUILD_ID
    )

    assert record.status == "child_reaped"
    assert record.returncode == 0

    assert not environment.runner._starting
    assert not environment.runner._supervisors
    assert not environment.runner._cancelled
    assert not environment.runner._signal_failures


@pytest.mark.parametrize("code", [
    1, 7, 125, 255,
])
def test_public_runner_failed_build(
    environment, code
):
    result = run(
        environment,
        f"raise SystemExit({code})",
    )

    assert result["success"] is False

    assert load_completion(
        environment.root, BUILD_ID
    ).returncode == 0


def test_public_runner_timeout(environment):
    result = run(
        environment,
        "import time; time.sleep(8)",
        timeout=0.5,
    )

    assert result["success"] is False
    assert "timed out" in result["message"]

    assert not environment.runner._starting
    assert not environment.runner._supervisors


def test_parallel_build_refused_without_lockout(
    environment
):
    environment.runner._starting.add(OTHER_ID)

    with pytest.raises(ProcessSessionError):
        run(environment)

    assert environment.runner._starting == {OTHER_ID}
    assert not environment.runner._signal_failures

    assert inspect_process_recovery(
        environment.root
    ).status == "no_evidence"


def test_existing_journal_refused_without_lockout(
    environment
):
    assert run(environment)["success"]

    with pytest.raises(ProcessSessionError):
        run(environment)

    assert not environment.runner._signal_failures
    assert not environment.runner._starting

    assert inspect_process_recovery(
        environment.root
    ).status == "children_reaped"


def test_public_runner_shutdown_after_completion(
    environment
):
    assert run(environment)["success"]

    assert environment.runner.shutdown() == 0


def test_late_cancel_marker_removed(
    environment, monkeypatch
):
    from app.services.build_engine import (
        supervised_execution,
    )

    def execute(runner, build_id, *args):
        runner._cancelled.add(build_id)
        return {"success": False}

    monkeypatch.setattr(
        supervised_execution,
        "execute_supervised_build",
        execute,
    )

    assert not run(environment)["success"]

    assert not environment.runner._cancelled
    assert not environment.runner._starting


def test_controlled_session_release(environment):
    assert run(environment)["success"]

    assert environment.runner._session_release_ready == {
        BUILD_ID
    }

    name = environment.runner.release_finished_session(
        BUILD_ID
    )

    assert name.startswith(".speedy-archive-")
    assert (environment.root / name).is_file()

    assert load_completion(
        environment.root, BUILD_ID
    ) is None

    assert inspect_process_recovery(
        environment.root
    ).status == "no_evidence"

    assert not environment.runner._session_release_ready


def test_release_without_completion_refused(environment):
    with pytest.raises(ProcessSessionError):
        environment.runner.release_finished_session(
            BUILD_ID
        )

    assert not environment.runner._signal_failures


def test_wrong_session_release_refused(environment):
    assert run(environment)["success"]

    with pytest.raises(ProcessSessionError):
        environment.runner.release_finished_session(
            OTHER_ID
        )

    assert environment.runner._session_release_ready == {
        BUILD_ID
    }

    assert load_completion(
        environment.root, BUILD_ID
    ) is not None


def test_duplicate_session_release_refused(environment):
    assert run(environment)["success"]

    name = environment.runner.release_finished_session(
        BUILD_ID
    )

    before = (environment.root / name).read_bytes()

    with pytest.raises(ProcessSessionError):
        environment.runner.release_finished_session(
            BUILD_ID
        )

    assert (environment.root / name).read_bytes() == before


@pytest.mark.parametrize("code", [1, 7, 125, 255])
def test_failed_build_journal_release(environment, code):
    assert not run(
        environment,
        f"raise SystemExit({code})",
    )["success"]

    environment.runner.release_finished_session(
        BUILD_ID
    )

    assert inspect_process_recovery(
        environment.root
    ).status == "no_evidence"


def test_timeout_journal_release(environment):
    assert not run(
        environment,
        "import time; time.sleep(8)",
        timeout=0.5,
    )["success"]

    environment.runner.release_finished_session(
        BUILD_ID
    )

    assert inspect_process_recovery(
        environment.root
    ).status == "no_evidence"


def test_release_during_active_build_refused(environment):
    assert run(environment)["success"]

    environment.runner._starting.add(OTHER_ID)

    with pytest.raises(ProcessSessionError):
        environment.runner.release_finished_session(
            BUILD_ID
        )

    assert load_completion(
        environment.root, BUILD_ID
    ) is not None

    assert BUILD_ID in (
        environment.runner._session_release_ready
    )


def test_release_during_shutdown_refused(environment):
    assert run(environment)["success"]

    environment.runner._shutting_down = True

    with pytest.raises(ProcessSessionError):
        environment.runner.release_finished_session(
            BUILD_ID
        )

    assert load_completion(
        environment.root, BUILD_ID
    ) is not None


def test_release_with_supervision_failure_refused(
    environment
):
    assert run(environment)["success"]

    environment.runner._remember_signal_failure(
        BUILD_ID,
        RuntimeError("Unresolved supervision failure"),
    )

    with pytest.raises(ProcessSessionError):
        environment.runner.release_finished_session(
            BUILD_ID
        )

    assert load_completion(
        environment.root, BUILD_ID
    ) is not None


def test_archive_failure_preserves_recovery_lockout(
    environment, monkeypatch
):
    from app.services.build_engine import runner as module

    assert run(environment)["success"]

    monkeypatch.setattr(
        module,
        "release_completed_process",
        Mock(side_effect=OSError("Archive failed")),
    )

    with pytest.raises(OSError):
        environment.runner.release_finished_session(
            BUILD_ID
        )

    assert BUILD_ID in (
        environment.runner.process_signal_failures()
    )

    assert BUILD_ID in (
        environment.runner._session_release_ready
    )

    assert load_completion(
        environment.root, BUILD_ID
    ) is not None


def test_legacy_session_release_refused():
    runner = BuildRunner(Mock())

    with pytest.raises(ProcessSessionError):
        runner.release_finished_session(BUILD_ID)


def test_monitor_failure_prevents_release(
    environment
):
    environment.monitor.finish.side_effect = OSError(
        "Monitor persistence failed"
    )

    with pytest.raises(OSError):
        run(environment)

    assert not environment.runner._session_release_ready

    with pytest.raises(ProcessSessionError):
        environment.runner.release_finished_session(
            BUILD_ID
        )

    assert load_completion(
        environment.root, BUILD_ID
    ) is not None


def test_cancel_before_start_has_no_release_proof(
    environment
):
    environment.runner._cancelled.add(BUILD_ID)

    result = run(environment)

    assert result["success"] is False
    assert not environment.runner._session_release_ready

    assert inspect_process_recovery(
        environment.root
    ).status == "no_evidence"


@pytest.mark.parametrize("count", [2, 3, 5])
def test_repeated_productive_builds(environment, count):
    archives = {}

    for index in range(count):
        build_id = f"{index + 1:032x}"

        result = environment.runner.run(
            build_id,
            [sys.executable, "-I", "-S", "-c", "pass"],
            environment.workspace,
            timeout_seconds=5,
        )

        assert result["success"] is True

        name = environment.runner.release_completed_task(
            build_id
        )

        archive = environment.root / name

        assert archive.is_file()
        assert name not in archives

        archives[name] = archive.read_bytes()

        assert inspect_process_recovery(
            environment.root
        ).status == "no_evidence"

        assert not environment.runner._starting
        assert not environment.runner._supervisors
        assert not environment.runner._session_release_ready
        assert not environment.runner._signal_failures

        for previous, content in archives.items():
            assert (
                environment.root / previous
            ).read_bytes() == content

    assert len(archives) == count
    assert environment.runner.shutdown() == 0


@pytest.mark.parametrize("code", [1, 7, 125, 255])
def test_failed_build_then_successful_build(
    environment, code
):
    assert not run(
        environment,
        f"raise SystemExit({code})",
    )["success"]

    environment.runner.release_completed_task(
        BUILD_ID
    )

    result = environment.runner.run(
        OTHER_ID,
        [sys.executable, "-I", "-S", "-c", "pass"],
        environment.workspace,
        timeout_seconds=5,
    )

    assert result["success"]

    environment.runner.release_completed_task(
        OTHER_ID
    )

    assert inspect_process_recovery(
        environment.root
    ).status == "no_evidence"


def test_timeout_then_successful_build(environment):
    assert not run(
        environment,
        "import time; time.sleep(8)",
        timeout=0.5,
    )["success"]

    environment.runner.release_completed_task(
        BUILD_ID
    )

    assert run(environment)["success"]

    environment.runner.release_completed_task(
        BUILD_ID
    )

    assert inspect_process_recovery(
        environment.root
    ).status == "no_evidence"


def test_task_release_without_process(environment):
    assert environment.runner.release_completed_task(
        BUILD_ID
    ) is None


def test_task_release_wrong_build_refused(environment):
    assert run(environment)["success"]

    with pytest.raises(ProcessSessionError):
        environment.runner.release_completed_task(
            OTHER_ID
        )

    assert load_completion(
        environment.root, BUILD_ID
    ) is not None


def test_task_release_deferred_during_shutdown(
    environment
):
    assert run(environment)["success"]

    environment.runner._shutting_down = True

    assert environment.runner.release_completed_task(
        BUILD_ID
    ) is None

    assert load_completion(
        environment.root, BUILD_ID
    ) is not None


def test_task_release_with_failure_refused(environment):
    assert run(environment)["success"]

    environment.runner._remember_signal_failure(
        BUILD_ID,
        RuntimeError("Recovery required"),
    )

    with pytest.raises(ProcessSessionError):
        environment.runner.release_completed_task(
            BUILD_ID
        )

    assert load_completion(
        environment.root, BUILD_ID
    ) is not None


def test_legacy_task_release_unchanged():
    runner = BuildRunner(Mock())

    assert runner.release_completed_task(
        BUILD_ID
    ) is None


def test_repeated_task_release_is_safe(environment):
    assert run(environment)["success"]

    name = environment.runner.release_completed_task(
        BUILD_ID
    )

    archive = environment.root / name
    content = archive.read_bytes()

    assert environment.runner.release_completed_task(
        BUILD_ID
    ) is None

    assert archive.read_bytes() == content


def test_missing_runtime_proof_preserves_journal(
    environment
):
    assert run(environment)["success"]

    environment.runner._session_release_ready.clear()

    with pytest.raises(ProcessSessionError):
        environment.runner.release_completed_task(
            BUILD_ID
        )

    assert load_completion(
        environment.root, BUILD_ID
    ) is not None
