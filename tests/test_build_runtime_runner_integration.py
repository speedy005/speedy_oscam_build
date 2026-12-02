"""Offline tests for protected runtime runner integration."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core import build_runtime
from app.core.instance_lock import (
    runtime_instance_lock,
    InstanceBusyError,
)
from app.core.runtime_layout import WRITABLE_DIRECTORIES
from app.core.runtime_state import (
    STATE_FILE,
    ACTIVE,
    CLEAN,
)
from app.services.build_engine import coordinator


@pytest.fixture
def environment(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    monitor = Mock()
    workspace_factory = Mock()
    runner_factory = Mock()

    monkeypatch.setattr(
        coordinator,
        "BuildWorkspaceManager",
        workspace_factory,
    )
    monkeypatch.setattr(
        coordinator,
        "BuildRunner",
        runner_factory,
    )

    return SimpleNamespace(
        root=root,
        monitor=monitor,
        workspace_factory=workspace_factory,
        runner_factory=runner_factory,
    )


def test_coordinator_legacy_constructor(environment):
    result = coordinator.BuildCoordinator(
        environment.monitor
    )

    environment.runner_factory.assert_called_once_with(
        environment.monitor
    )

    assert result.runner is environment.runner_factory.return_value


def test_coordinator_protected_constructor(environment):
    result = coordinator.BuildCoordinator(
        environment.monitor,
        process_root=environment.root,
    )

    environment.runner_factory.assert_called_once_with(
        environment.monitor,
        process_root=environment.root,
    )

    assert result.runner is environment.runner_factory.return_value


def test_protected_coordinator_shares_monitor(environment):
    result = coordinator.BuildCoordinator(
        environment.monitor,
        process_root=environment.root,
    )

    assert result.monitor is environment.monitor

    environment.workspace_factory.assert_called_once_with(
        environment.monitor
    )

    environment.runner_factory.assert_called_once_with(
        environment.monitor,
        process_root=environment.root,
    )


def test_real_runner_receives_process_root(tmp_path, monkeypatch):
    monkeypatch.setattr(
        coordinator,
        "BuildWorkspaceManager",
        Mock(),
    )

    monitor = Mock()

    result = coordinator.BuildCoordinator(
        monitor,
        process_root=tmp_path,
    )

    assert result.runner._process_root == tmp_path
    assert result.runner.monitor is monitor
    assert result.runner.shutdown() == 0


def test_real_runner_legacy_mode(monkeypatch):
    monkeypatch.setattr(
        coordinator,
        "BuildWorkspaceManager",
        Mock(),
    )

    result = coordinator.BuildCoordinator(Mock())

    assert result.runner._process_root is None
    assert result.runner.shutdown() == 0


def test_runtime_creates_protected_runner_under_lock(
    environment, monkeypatch
):
    root = environment.root

    configuration = SimpleNamespace(
        DATA_DIR=root,
        ensure_runtime_dirs=Mock(),
        **{
            name: root / name.lower()
            for name in WRITABLE_DIRECTORIES
        },
    )

    monkeypatch.setattr(
        build_runtime,
        "BuildLogMonitor",
        Mock(return_value=environment.monitor),
    )

    runner = Mock()
    runner.shutdown.return_value = 0

    def create_runner(monitor, *, process_root, supervised):
        assert monitor is environment.monitor
        assert process_root == root
        assert supervised is True
        assert (root / STATE_FILE).read_bytes() == ACTIVE

        with pytest.raises(InstanceBusyError):
            with runtime_instance_lock(root):
                pass

        return runner

    environment.runner_factory.side_effect = create_runner

    with build_runtime.managed_build_runtime(
        configuration
    ) as runtime:
        assert runtime.runner is runner
        assert runtime.coordinator.runner is runner
        assert runtime.monitor is environment.monitor

    runner.shutdown.assert_called_once()

    assert (root / STATE_FILE).read_bytes() == CLEAN

    with runtime_instance_lock(root):
        pass


def test_runtime_real_protected_runner(
    tmp_path, monkeypatch
):
    root = tmp_path / "runtime"

    configuration = SimpleNamespace(
        DATA_DIR=root,
        ensure_runtime_dirs=Mock(),
        **{
            name: root / name.lower()
            for name in WRITABLE_DIRECTORIES
        },
    )

    monkeypatch.setattr(
        build_runtime,
        "BuildLogMonitor",
        Mock(return_value=Mock()),
    )

    monkeypatch.setattr(
        coordinator,
        "BuildWorkspaceManager",
        Mock(),
    )

    spawn = Mock(
        side_effect=AssertionError(
            "Process launch forbidden in this test."
        )
    )

    from app.services.build_engine import runner

    monkeypatch.setattr(
        runner.subprocess, "Popen", spawn
    )

    with build_runtime.managed_build_runtime(
        configuration
    ) as runtime:
        assert runtime.runner._process_root == root
        assert runtime.runner._supervised is True
        assert runtime.runner is runtime.coordinator.runner

    spawn.assert_not_called()

    assert (root / STATE_FILE).read_bytes() == CLEAN
