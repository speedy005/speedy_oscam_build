"""Offline tests for protected build service initialization."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import build_runtime
from app.core.instance_lock import (
    runtime_instance_lock,
    InstanceBusyError,
    InstanceLockError,
)
from app.core.runtime_layout import WRITABLE_DIRECTORIES
from app.services.build_engine.monitor import BuildLogMonitor


@pytest.fixture
def environment(tmp_path, monkeypatch):
    root = tmp_path / "runtime"

    configuration = SimpleNamespace(
        DATA_DIR=root,
        ensure_runtime_dirs=Mock(),
        **{
            name: root / name.lower()
            for name in WRITABLE_DIRECTORIES
        },
    )

    monitor = Mock()
    runner = Mock()
    runner.shutdown.return_value = 0

    coordinator = Mock()
    coordinator.runner = runner

    monitor_factory = Mock(return_value=monitor)
    coordinator_factory = Mock(return_value=coordinator)

    monkeypatch.setattr(
        build_runtime, "BuildLogMonitor", monitor_factory
    )

    monkeypatch.setattr(
        build_runtime, "BuildCoordinator", coordinator_factory
    )

    return SimpleNamespace(
        root=root,
        config=configuration,
        monitor=monitor,
        runner=runner,
        coordinator=coordinator,
        monitor_factory=monitor_factory,
        coordinator_factory=coordinator_factory,
    )


def assert_locked(root):
    with pytest.raises(InstanceBusyError):
        with runtime_instance_lock(root):
            pass


def assert_released(root):
    with runtime_instance_lock(root):
        pass


def test_services_share_monitor(environment):
    with build_runtime.managed_build_runtime(
        environment.config
    ) as runtime:
        assert runtime.monitor is environment.monitor
        assert runtime.coordinator is environment.coordinator
        assert runtime.runner is environment.runner

    environment.coordinator_factory.assert_called_once_with(
        environment.monitor,
        process_root=environment.root,
        supervised=True,
    )


def test_monitor_uses_configured_log_directory(environment):
    with build_runtime.managed_build_runtime(environment.config):
        pass

    environment.monitor_factory.assert_called_once_with(
        log_dir=environment.config.LOG_DIR
    )


def test_lock_before_directory_initialization(environment):
    environment.config.ensure_runtime_dirs.side_effect = (
        lambda: assert_locked(environment.root)
    )

    with build_runtime.managed_build_runtime(environment.config):
        pass


def test_lock_before_monitor_initialization(environment):
    def create(**kwargs):
        assert_locked(environment.root)
        return environment.monitor

    environment.monitor_factory.side_effect = create

    with build_runtime.managed_build_runtime(environment.config):
        pass


def test_lock_before_coordinator_initialization(environment):
    def create(monitor, *, process_root, supervised):
        assert_locked(environment.root)
        assert process_root == environment.root
        assert supervised is True
        return environment.coordinator

    environment.coordinator_factory.side_effect = create

    with build_runtime.managed_build_runtime(environment.config):
        pass


def test_lock_held_during_runtime(environment):
    with build_runtime.managed_build_runtime(environment.config):
        assert_locked(environment.root)


def test_lock_held_during_shutdown(environment):
    def shutdown():
        assert_locked(environment.root)
        return 0

    environment.runner.shutdown.side_effect = shutdown

    with build_runtime.managed_build_runtime(environment.config):
        pass

    environment.runner.shutdown.assert_called_once()
    assert_released(environment.root)


def test_duplicate_runtime_refused_before_initialization(environment):
    with runtime_instance_lock(environment.root):
        with pytest.raises(InstanceBusyError):
            with build_runtime.managed_build_runtime(
                environment.config
            ):
                pytest.fail("Unexpected runtime initialization")

    environment.config.ensure_runtime_dirs.assert_not_called()
    environment.monitor_factory.assert_not_called()
    environment.coordinator_factory.assert_not_called()


def test_invalid_layout_refused(environment, tmp_path):
    environment.config.LOG_DIR = tmp_path / "external"

    with pytest.raises(InstanceLockError):
        with build_runtime.managed_build_runtime(environment.config):
            pass

    environment.monitor_factory.assert_not_called()
    assert not environment.root.exists()


def test_release_after_monitor_failure(environment):
    environment.monitor_factory.side_effect = OSError(
        "Simulated metadata error"
    )

    with pytest.raises(OSError):
        with build_runtime.managed_build_runtime(environment.config):
            pass

    environment.coordinator_factory.assert_not_called()
    assert_released(environment.root)


def test_release_after_coordinator_failure(environment):
    environment.coordinator_factory.side_effect = RuntimeError(
        "Simulated initialization failure"
    )

    with pytest.raises(RuntimeError):
        with build_runtime.managed_build_runtime(environment.config):
            pass

    assert_released(environment.root)


def test_shutdown_after_runtime_exception(environment):
    with pytest.raises(RuntimeError, match="Simulated runtime"):
        with build_runtime.managed_build_runtime(environment.config):
            raise RuntimeError("Simulated runtime failure")

    environment.runner.shutdown.assert_called_once()
    assert_released(environment.root)


def test_release_after_shutdown_exception(environment):
    environment.runner.shutdown.side_effect = OSError(
        "Simulated shutdown failure"
    )

    with pytest.raises(OSError):
        with build_runtime.managed_build_runtime(environment.config):
            pass

    assert_released(environment.root)


def test_incomplete_shutdown_is_reported(environment):
    environment.runner.shutdown.return_value = 1

    with pytest.raises(RuntimeError, match="shutdown incomplete"):
        with build_runtime.managed_build_runtime(environment.config):
            pass


def test_busy_runtime_preserves_persisted_metadata(
    environment, monkeypatch
):
    monkeypatch.setattr(
        build_runtime, "BuildLogMonitor", BuildLogMonitor
    )

    with runtime_instance_lock(environment.root):
        monitor = BuildLogMonitor(environment.config.LOG_DIR)
        session = monitor.create_session("Offline recovery test")

        from pathlib import Path

        metadata = Path(session["metadata_file"])
        before = metadata.read_bytes()

        with pytest.raises(InstanceBusyError):
            with build_runtime.managed_build_runtime(
                environment.config
            ):
                pass

        assert metadata.read_bytes() == before
        assert monitor.get_session(
            session["build_id"]
        )["status"] == "running"


def test_recovery_occurs_under_owned_runtime(
    environment, monkeypatch
):
    with runtime_instance_lock(environment.root):
        previous = BuildLogMonitor(environment.config.LOG_DIR)
        session = previous.create_session("Interrupted session")

    def create(**kwargs):
        assert_locked(environment.root)
        return BuildLogMonitor(**kwargs)

    monkeypatch.setattr(
        build_runtime, "BuildLogMonitor", create
    )

    with build_runtime.managed_build_runtime(
        environment.config
    ) as runtime:
        recovered = runtime.monitor.get_session(
            session["build_id"]
        )

        assert recovered["status"] == "interrupted"

    assert_released(environment.root)


def test_runtime_shutdown_retries_under_instance_lock(
    environment
):
    results = iter([2, 1, 0])

    def shutdown():
        assert_locked(environment.root)
        return next(results)

    environment.runner.shutdown.side_effect = shutdown

    with build_runtime.managed_build_runtime(
        environment.config
    ):
        pass

    assert environment.runner.shutdown.call_count == 3
    assert_released(environment.root)


from app.core.runtime_state import (
    STATE_FILE,
    ACTIVE,
    CLEAN,
    RuntimeRecoveryRequired,
)


def read_runtime_state(environment):
    return (
        environment.root / STATE_FILE
    ).read_bytes()


def test_active_state_before_directory_initialization(
    environment
):
    def initialize():
        assert_locked(environment.root)
        assert read_runtime_state(environment) == ACTIVE

    environment.config.ensure_runtime_dirs.side_effect = (
        initialize
    )

    with build_runtime.managed_build_runtime(
        environment.config
    ):
        pass


def test_active_state_before_monitor_initialization(
    environment
):
    def initialize(**kwargs):
        assert_locked(environment.root)
        assert read_runtime_state(environment) == ACTIVE
        return environment.monitor

    environment.monitor_factory.side_effect = initialize

    with build_runtime.managed_build_runtime(
        environment.config
    ):
        pass


def test_active_state_during_runtime(environment):
    with build_runtime.managed_build_runtime(
        environment.config
    ):
        assert read_runtime_state(environment) == ACTIVE


def test_active_state_during_shutdown(environment):
    def shutdown():
        assert_locked(environment.root)
        assert read_runtime_state(environment) == ACTIVE
        return 0

    environment.runner.shutdown.side_effect = shutdown

    with build_runtime.managed_build_runtime(
        environment.config
    ):
        pass

    assert read_runtime_state(environment) == CLEAN


def test_clean_state_after_successful_shutdown(environment):
    with build_runtime.managed_build_runtime(
        environment.config
    ):
        pass

    assert read_runtime_state(environment) == CLEAN
    assert_released(environment.root)


def test_restart_after_successful_shutdown(environment):
    for _ in range(2):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            assert read_runtime_state(environment) == ACTIVE

        assert read_runtime_state(environment) == CLEAN

    assert environment.monitor_factory.call_count == 2


def test_failed_shutdown_blocks_next_runtime(environment):
    environment.runner.shutdown.return_value = 1

    with pytest.raises(
        RuntimeError, match="shutdown incomplete"
    ):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pass

    assert read_runtime_state(environment) == ACTIVE

    environment.monitor_factory.reset_mock()
    environment.config.ensure_runtime_dirs.reset_mock()

    with pytest.raises(RuntimeRecoveryRequired):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pytest.fail("Unsafe runtime restart")

    environment.monitor_factory.assert_not_called()
    environment.config.ensure_runtime_dirs.assert_not_called()


def test_shutdown_exception_preserves_active_state(
    environment
):
    environment.runner.shutdown.side_effect = OSError(
        "Simulated shutdown failure"
    )

    with pytest.raises(OSError):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pass

    assert read_runtime_state(environment) == ACTIVE


def test_monitor_failure_preserves_active_state(
    environment
):
    environment.monitor_factory.side_effect = OSError(
        "Simulated monitor failure"
    )

    with pytest.raises(OSError):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pass

    assert read_runtime_state(environment) == ACTIVE


def test_coordinator_failure_preserves_active_state(
    environment
):
    environment.coordinator_factory.side_effect = (
        RuntimeError("Simulated coordinator failure")
    )

    with pytest.raises(RuntimeError):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pass

    assert read_runtime_state(environment) == ACTIVE


def test_directory_failure_preserves_active_state(
    environment
):
    environment.config.ensure_runtime_dirs.side_effect = (
        OSError("Simulated directory failure")
    )

    with pytest.raises(OSError):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pass

    assert read_runtime_state(environment) == ACTIVE
    environment.monitor_factory.assert_not_called()


def test_corrupt_state_blocks_all_initialization(environment):
    with runtime_instance_lock(environment.root):
        path = environment.root / STATE_FILE
        path.write_bytes(b"corrupt")
        path.chmod(0o600)

    with pytest.raises(RuntimeRecoveryRequired):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pass

    environment.monitor_factory.assert_not_called()
    environment.coordinator_factory.assert_not_called()
    environment.config.ensure_runtime_dirs.assert_not_called()

    assert read_runtime_state(environment) == b"corrupt"


def test_successful_retry_clears_active_state(environment):
    environment.runner.shutdown.side_effect = [2, 1, 0]

    with build_runtime.managed_build_runtime(
        environment.config
    ):
        pass

    assert read_runtime_state(environment) == CLEAN


def test_completion_runs_under_instance_lock(
    environment, monkeypatch
):
    original = build_runtime.complete_runtime

    def complete(root):
        assert_locked(environment.root)
        assert read_runtime_state(environment) == ACTIVE
        original(root)

    monkeypatch.setattr(
        build_runtime, "complete_runtime", complete
    )

    with build_runtime.managed_build_runtime(
        environment.config
    ):
        pass

    assert read_runtime_state(environment) == CLEAN


def test_completion_failure_blocks_restart(
    environment, monkeypatch
):
    def fail(root):
        raise RuntimeRecoveryRequired(
            "Simulated completion failure"
        )

    monkeypatch.setattr(
        build_runtime, "complete_runtime", fail
    )

    with pytest.raises(RuntimeRecoveryRequired):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pass

    assert read_runtime_state(environment) == ACTIVE

    environment.monitor_factory.reset_mock()

    with pytest.raises(RuntimeRecoveryRequired):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pass

    environment.monitor_factory.assert_not_called()


# Persistent process evidence lifecycle tests

from app.core.process_reservation import reserve_process_start
from app.core import runtime_recovery as process_recovery_guard

PROCESS_BUILD_ID = "b" * 32


def test_pending_process_blocks_first_runtime(environment):
    with runtime_instance_lock(environment.root):
        reserve_process_start(
            environment.root, PROCESS_BUILD_ID
        )

    with pytest.raises(RuntimeRecoveryRequired):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pytest.fail("Runtime unexpectedly started.")

    environment.config.ensure_runtime_dirs.assert_not_called()
    environment.monitor_factory.assert_not_called()
    environment.coordinator_factory.assert_not_called()

    assert not (environment.root / STATE_FILE).exists()
    assert_released(environment.root)


def test_pending_process_blocks_clean_restart(environment):
    with build_runtime.managed_build_runtime(
        environment.config
    ):
        pass

    assert read_runtime_state(environment) == CLEAN

    with runtime_instance_lock(environment.root):
        reserve_process_start(
            environment.root, PROCESS_BUILD_ID
        )

    environment.monitor_factory.reset_mock()
    environment.coordinator_factory.reset_mock()

    with pytest.raises(RuntimeRecoveryRequired):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pytest.fail("Runtime unexpectedly restarted.")

    environment.monitor_factory.assert_not_called()
    environment.coordinator_factory.assert_not_called()
    assert read_runtime_state(environment) == CLEAN
    assert_released(environment.root)


def test_process_created_during_runtime_blocks_clean(environment):
    with pytest.raises(RuntimeRecoveryRequired):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            assert_locked(environment.root)
            reserve_process_start(
                environment.root, PROCESS_BUILD_ID
            )

    environment.runner.shutdown.assert_called_once()
    assert read_runtime_state(environment) == ACTIVE
    assert_released(environment.root)


def test_process_created_during_shutdown_blocks_clean(environment):
    def shutdown():
        assert_locked(environment.root)
        reserve_process_start(
            environment.root, PROCESS_BUILD_ID
        )
        return 0

    environment.runner.shutdown.side_effect = shutdown

    with pytest.raises(RuntimeRecoveryRequired):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pass

    assert read_runtime_state(environment) == ACTIVE
    assert_released(environment.root)


def test_invalid_process_evidence_blocks_initialization(environment):
    with runtime_instance_lock(environment.root):
        invalid = environment.root / ".speedy-process-invalid.json"
        invalid.write_bytes(b"invalid evidence")

    with pytest.raises(RuntimeRecoveryRequired):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            pytest.fail("Invalid evidence was accepted.")

    environment.monitor_factory.assert_not_called()
    environment.coordinator_factory.assert_not_called()

    assert invalid.read_bytes() == b"invalid evidence"
    assert_released(environment.root)


def test_runtime_process_checks_hold_instance_lock(
    environment, monkeypatch
):
    original = process_recovery_guard.inspect_process_recovery
    observations = []

    def inspect(root):
        assert_locked(root)
        observations.append(root)
        return original(root)

    monkeypatch.setattr(
        process_recovery_guard,
        "inspect_process_recovery",
        inspect,
    )

    with build_runtime.managed_build_runtime(
        environment.config
    ):
        pass

    assert observations == [
        environment.root,
        environment.root,
    ]

    assert read_runtime_state(environment) == CLEAN
    assert_released(environment.root)


def test_process_inspection_failure_blocks_clean(
    environment, monkeypatch
):
    with pytest.raises(RuntimeRecoveryRequired):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            def unavailable(root):
                raise OSError("Simulated journal read failure")

            from app.core import process_recovery

            monkeypatch.setattr(
                process_recovery,
                "open_root",
                unavailable,
            )

    environment.runner.shutdown.assert_called_once()
    assert read_runtime_state(environment) == ACTIVE
    assert_released(environment.root)


def test_runtime_preserves_pending_process_record(environment):
    with pytest.raises(RuntimeRecoveryRequired):
        with build_runtime.managed_build_runtime(
            environment.config
        ):
            reserve_process_start(
                environment.root, PROCESS_BUILD_ID
            )

            record = environment.root / (
                ".speedy-process-"
                + PROCESS_BUILD_ID
                + ".json"
            )

            before = record.read_bytes()
            modified = record.stat().st_mtime_ns

    assert record.read_bytes() == before
    assert record.stat().st_mtime_ns == modified
    assert read_runtime_state(environment) == ACTIVE
    assert_released(environment.root)
