"""Offline coordinator workspace protection tests."""

from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from app.core import config
from app.services.build_engine import workspace_guard
from app.services.build_engine import coordinator as module
from app.services.build_engine.coordinator import BuildCoordinator
from app.services.build_engine.config_recovery_guard import (
    RecoveryOperationBlocked,
)
from app.services.patch_manager.workspace_lock import (
    lock_workspace,
    WorkspaceBusyError,
)
from app.services.patch_manager.workspace_scope import (
    workspace_operation_scope,
)
from app.services.toolchain_manager.operation_scope import (
    toolchain_operation,
)
from app.services.toolchain_manager.process_lock import (
    ToolchainBusyError,
)


BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path, monkeypatch):
    workspaces = tmp_path / "workspaces"
    workspace = workspaces / BUILD_ID
    workspace.mkdir(parents=True)
    (workspace / "config.h").write_text("/* Synthetic OSCam test configuration */\n", encoding="utf-8")

    toolchains = tmp_path / "toolchains"
    toolchains.mkdir()

    monkeypatch.setattr(
        config, "WORKSPACE_DIR", workspaces
    )
    monkeypatch.setattr(
        config, "TOOLCHAIN_DIR", toolchains
    )
    monkeypatch.setattr(
        config, "BACKUP_DIR", tmp_path / "backups"
    )
    profiles = tmp_path / "profiles"
    profiles.mkdir()

    monkeypatch.setattr(
        config, "PROFILE_DIR", profiles
    )

    session = {
        "status": "running",
        "toolchain": "native",
        "workspace_path": str(workspace),
        "source_id": "oscam-main",
    }

    monitor = Mock()
    monitor.get_session.side_effect = (
        lambda build_id: dict(session)
    )

    coordinator = BuildCoordinator(monitor)
    coordinator.preflight = Mock(
        return_value=Mock(ready=True, errors=[])
    )
    coordinator.recipe = Mock(
        return_value=["simulated-command"]
    )
    coordinator.runner.run_managed = Mock(
        return_value={"status": "success"}
    )

    return coordinator, workspace, session, toolchains


def assert_locked(workspace):
    with pytest.raises(WorkspaceBusyError):
        with lock_workspace(workspace):
            pytest.fail("Workspace unexpectedly unlocked")


def test_execute_holds_workspace_lock(environment):
    coordinator, workspace, _, _ = environment

    def runner(*args, **kwargs):
        assert_locked(workspace)
        return {"status": "success"}

    coordinator.runner.run_managed.side_effect = runner

    assert coordinator.execute(
        BUILD_ID, ["simulated-command"]
    )["status"] == "success"

    with lock_workspace(workspace):
        pass


def test_recipe_holds_lock_before_preflight(environment):
    coordinator, workspace, _, _ = environment

    def preflight(*args):
        assert_locked(workspace)
        return Mock(ready=True, errors=[])

    coordinator.preflight.side_effect = preflight

    coordinator.execute_recipe(BUILD_ID)

    coordinator.runner.run_managed.assert_called_once()


@pytest.mark.parametrize("method,args", [
    ("execute", (["simulated-command"],)),
    ("execute_recipe", ()),
    ("execute_and_publish", ("oscam-test",)),
])
def test_busy_workspace_blocks_build(
    environment, method, args
):
    coordinator, workspace, _, _ = environment

    with lock_workspace(workspace):
        with pytest.raises(WorkspaceBusyError):
            getattr(coordinator, method)(BUILD_ID, *args)

    coordinator.preflight.assert_not_called()
    coordinator.runner.run_managed.assert_not_called()


def test_exception_releases_workspace(environment):
    coordinator, workspace, _, _ = environment

    coordinator.runner.run_managed.side_effect = (
        RuntimeError("Simulated failure")
    )

    with pytest.raises(RuntimeError, match="Simulated"):
        coordinator.execute(
            BUILD_ID, ["simulated-command"]
        )

    with lock_workspace(workspace):
        pass


def test_recovery_rechecked_inside_lock(
    environment, monkeypatch
):
    coordinator, workspace, _, _ = environment

    calls = []

    def recovery(build_id):
        calls.append(build_id)

        if len(calls) == 2:
            assert_locked(workspace)
            raise RecoveryOperationBlocked(
                "Simulated pending recovery"
            )

    monkeypatch.setattr(
        workspace_guard,
        "require_build_recovery_clear",
        recovery,
    )

    with pytest.raises(RecoveryOperationBlocked):
        coordinator.execute_recipe(BUILD_ID)

    assert len(calls) == 2
    coordinator.preflight.assert_not_called()
    coordinator.runner.run_managed.assert_not_called()

    with lock_workspace(workspace):
        pass


def test_session_change_rejected(
    environment, monkeypatch
):
    coordinator, workspace, session, _ = environment

    original = workspace_guard.workspace_operation_scope

    @contextmanager
    def changed(path):
        with original(path):
            session["source_id"] = "changed-source"
            yield path

    monkeypatch.setattr(
        workspace_guard,
        "workspace_operation_scope",
        changed,
    )

    with pytest.raises(ValueError, match="session changed"):
        coordinator.execute_recipe(BUILD_ID)

    coordinator.preflight.assert_not_called()
    coordinator.runner.run_managed.assert_not_called()


def test_toolchain_and_workspace_lock_order(environment):
    coordinator, workspace, session, toolchains = environment

    session["toolchain"] = "vuplus4k_arm"

    def runner(*args, **kwargs):
        assert_locked(workspace)

        with pytest.raises(ToolchainBusyError):
            with toolchain_operation(toolchains):
                pytest.fail("Maintenance unexpectedly allowed")

        with workspace_operation_scope(workspace):
            pass

        return {"status": "success"}

    coordinator.runner.run_managed.side_effect = runner

    coordinator.execute(
        BUILD_ID, ["simulated-command"]
    )

    with toolchain_operation(toolchains):
        pass

    with lock_workspace(workspace):
        pass


def test_publication_and_packaging_hold_lock(
    environment, monkeypatch
):
    coordinator, workspace, session, _ = environment

    from app.services.build_engine import library_packaging

    events = []

    def runner(*args, **kwargs):
        assert_locked(workspace)
        events.append("execution")
        session["status"] = "success"
        return dict(session)

    def publish(*args, **kwargs):
        assert_locked(workspace)
        events.append("publication")
        return workspace.parent / "oscam-test"

    def package(*args, **kwargs):
        assert_locked(workspace)
        events.append("packaging")
        return {"status": "success"}

    coordinator.runner.run_managed.side_effect = runner

    monkeypatch.setattr(
        module,
        "create_build_recipe",
        lambda *args, **kwargs: ["simulated-command"],
    )
    monkeypatch.setattr(
        module, "publish_successful_build", publish
    )
    monkeypatch.setattr(
        library_packaging, "package_published_build", package
    )

    coordinator.monitor.set_publication_status.return_value = {
        "status": "success",
        "publication_status": "published",
    }

    result = coordinator.execute_and_publish(
        BUILD_ID, "oscam-test"
    )

    assert result["publication_status"] == "published"

    assert events == [
        "execution",
        "publication",
        "packaging",
    ]

    with lock_workspace(workspace):
        pass
