"""Offline tests for build toolchain protection."""

import pytest

from app.services.build_engine import toolchain_guard
from app.services.build_engine.coordinator import BuildCoordinator
from app.services.toolchain_manager.operation_scope import (
    toolchain_operation,
)
from app.services.toolchain_manager.process_lock import (
    ToolchainBusyError,
)


class FakeMonitor:
    def __init__(self, toolchain):
        self.session = {
            "status": "running",
            "toolchain": toolchain,
        }

    def get_session(self, build_id):
        return dict(self.session)


class FakeCoordinator:
    def __init__(self, toolchain):
        self.monitor = FakeMonitor(toolchain)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(
        toolchain_guard.config,
        "TOOLCHAIN_DIR",
        tmp_path,
    )
    monkeypatch.setattr(
        toolchain_guard.config,
        "BACKUP_DIR",
        tmp_path / "backups",
    )
    return tmp_path


def test_build_blocks_maintenance(root):
    @toolchain_guard.protected_toolchain_build
    def build(self, build_id):
        with pytest.raises(ToolchainBusyError):
            with toolchain_operation(root):
                pytest.fail("Maintenance unexpectedly allowed")

        return "success"

    assert build(
        FakeCoordinator("test_toolchain"), "test"
    ) == "success"


def test_maintenance_blocks_build(root):
    @toolchain_guard.protected_toolchain_build
    def build(self, build_id):
        pytest.fail("Build unexpectedly executed")

    with toolchain_operation(root):
        with pytest.raises(RuntimeError):
            build(FakeCoordinator("test_toolchain"), "test")


def test_native_without_toolchain_root(root, monkeypatch):
    missing = root / "missing"

    monkeypatch.setattr(
        toolchain_guard.config,
        "TOOLCHAIN_DIR",
        missing,
    )

    @toolchain_guard.protected_toolchain_build
    def build(self, build_id):
        return "native success"

    assert build(
        FakeCoordinator("native"), "test"
    ) == "native success"

    assert not missing.exists()


def test_nested_build_access(root):
    @toolchain_guard.protected_toolchain_build
    def inner(self, build_id):
        return "success"

    @toolchain_guard.protected_toolchain_build
    def outer(self, build_id):
        return inner(self, build_id)

    assert outer(
        FakeCoordinator("test_toolchain"), "test"
    ) == "success"


def test_exception_releases_lock(root):
    @toolchain_guard.protected_toolchain_build
    def build(self, build_id):
        raise RuntimeError("Simulated build failure")

    with pytest.raises(
        RuntimeError,
        match="Simulated build failure",
    ):
        build(FakeCoordinator("test_toolchain"), "test")

    with toolchain_operation(root):
        pass


def test_cancelled_session_rejected(root):
    coordinator = FakeCoordinator("test_toolchain")
    coordinator.monitor.session["status"] = "cancelled"

    @toolchain_guard.protected_toolchain_build
    def build(self, build_id):
        pytest.fail("Cancelled build unexpectedly executed")

    with pytest.raises(ValueError):
        build(coordinator, "test")


@pytest.mark.parametrize(
    "name",
    ["execute", "execute_recipe", "execute_and_publish"],
)
def test_coordinator_method_protected(name):
    method = getattr(BuildCoordinator, name)
    assert hasattr(method, "__wrapped__")


def test_direct_execute_holds_lock(root, monkeypatch):
    from app.core import config
    from app.services.build_engine.workspace_manager import (
        BuildWorkspaceManager,
    )

    workspaces = root / "workspaces"
    workspace = workspaces / ("b" * 32)
    workspace.mkdir(parents=True)
    (workspace / "config.h").write_text(
        "/* Synthetic OSCam test configuration */\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        config, "WORKSPACE_DIR", workspaces
    )
    profiles = root / "profiles"
    profiles.mkdir()

    monkeypatch.setattr(
        config, "PROFILE_DIR", profiles
    )
    coordinator = object.__new__(BuildCoordinator)
    coordinator.monitor = FakeMonitor("test_toolchain")
    coordinator.monitor.session["workspace_path"] = str(workspace)
    coordinator.workspaces = BuildWorkspaceManager(
        coordinator.monitor
    )

    class FakeRunner:
        def run_managed(self, *args, **kwargs):
            with pytest.raises(ToolchainBusyError):
                with toolchain_operation(root):
                    pytest.fail("Maintenance unexpectedly allowed")

            return {"status": "success"}

    coordinator.runner = FakeRunner()

    result = coordinator.execute(
        "b" * 32,
        ["simulated-command"],
    )

    assert result["status"] == "success"

    with toolchain_operation(root):
        pass
