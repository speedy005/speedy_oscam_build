"""Offline integration tests for coordinator recovery guards."""

from unittest.mock import Mock

import pytest

from app.core import config

from app.services.build_engine.coordinator import (
    BuildCoordinator,
)

from app.services.build_engine.config_recovery_guard import (
    RecoveryOperationBlocked,
)

from app.services.build_engine.config_recovery_storage import (
    make_recovery_record,
    save_recovery_record,
)


BUILD_ID = "a" * 32


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monkeypatch.setattr(
        config, "BACKUP_DIR", tmp_path / "backups"
    )

    monitor = Mock()

    monitor.get_session.return_value = {
        "build_id": BUILD_ID,
        "status": "running",
        "toolchain": "native",
        "workspace_path": str(tmp_path / "workspace"),
    }

    coordinator = object.__new__(BuildCoordinator)
    coordinator.monitor = monitor
    coordinator.runner = Mock()
    coordinator.workspaces = Mock()
    coordinator.preflight = Mock()
    coordinator.recipe = Mock()

    root = (
        config.BACKUP_DIR
        / "configuration"
        / "recovery"
    )

    return coordinator, root


@pytest.mark.parametrize("method,args", [
    ("prepare", ()),
    ("execute_recipe", ()),
    ("execute", (["simulated-command"],)),
    ("execute_and_publish", ("oscam-test",)),
])
@pytest.mark.parametrize("state", [
    "pending",
    "corrupt",
])
def test_recovery_blocks_coordinator(
    environment, method, args, state
):
    coordinator, root = environment

    if state == "pending":
        record = make_recovery_record(
            BUILD_ID,
            backup_id="b" * 64,
            original_sha256="c" * 64,
            rules_sha256="d" * 64,
            recipe_sha256="e" * 64,
            candidate_sha256="f" * 64,
        )

        save_recovery_record(root, record)

    else:
        root.mkdir(parents=True)

        (root / f"{BUILD_ID}.json").write_text(
            "corrupt"
        )

    with pytest.raises(RecoveryOperationBlocked):
        getattr(coordinator, method)(BUILD_ID, *args)

    coordinator.runner.run_managed.assert_not_called()
    coordinator.workspaces.prepare.assert_not_called()
    coordinator.preflight.assert_not_called()
    coordinator.recipe.assert_not_called()

    coordinator.monitor.set_publication_status.assert_not_called()

    assert (root / f"{BUILD_ID}.json").exists()


def test_unknown_build_checked_first(environment):
    coordinator, root = environment

    coordinator.monitor.get_session.side_effect = (
        KeyError("unknown")
    )

    with pytest.raises(KeyError):
        coordinator.prepare("nonexistent")

    coordinator.workspaces.prepare.assert_not_called()

    assert not root.exists()
