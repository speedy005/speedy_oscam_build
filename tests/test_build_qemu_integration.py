"""Integration tests for optional passive post-publication QEMU planning."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.services.build_engine.coordinator import BuildCoordinator
from app.services.build_engine.monitor import BuildLogMonitor


@pytest.fixture(autouse=True)
def isolated_publication_environment(tmp_path, monkeypatch):
    from app.core import config

    workspaces = tmp_path / "workspaces"
    toolchains = tmp_path / "toolchains"
    profiles = tmp_path / "profiles"

    for directory in (workspaces, toolchains, profiles):
        directory.mkdir()

    monkeypatch.setattr(
        config, "WORKSPACE_DIR", workspaces
    )
    monkeypatch.setattr(
        config, "TOOLCHAIN_DIR", toolchains
    )
    monkeypatch.setattr(
        config, "PROFILE_DIR", profiles
    )
    monkeypatch.setattr(
        config, "BACKUP_DIR", tmp_path / "backups"
    )


def _assign_test_workspace(monitor, build_id):
    from app.core import config

    workspace = Path(config.WORKSPACE_DIR) / build_id
    workspace.mkdir()
    (workspace / "config.h").write_text("/* Synthetic OSCam test configuration */\n", encoding="utf-8")

    monitor.assign_workspace(
        build_id, str(workspace)
    )

    return workspace



BINARY_NAME = "oscam-test-vuplus4k_arm"
MODULE = "app.services.build_engine.coordinator"


def _setup(tmp_path):
    monitor = BuildLogMonitor(tmp_path)
    coordinator = BuildCoordinator(monitor)
    session = monitor.create_session(
        "QEMU-Integrationstest",
        "vuplus4k_arm",
        source_id="test-source",
    )
    build_id = session["build_id"]
    _assign_test_workspace(monitor, build_id)

    return monitor, coordinator, build_id


def _execute_success(monitor, build_id):
    def execute(*args, **kwargs):
        monitor.finish(build_id, success=True)
        return monitor.get_session(build_id)
    return execute


def _execute_failure(monitor, build_id):
    def execute(*args, **kwargs):
        monitor.finish(build_id, success=False)
        return monitor.get_session(build_id)
    return execute


def test_default_publication_does_not_plan_qemu(tmp_path):
    monitor, coordinator, build_id = _setup(tmp_path)

    with (
        patch.object(
            coordinator, "preflight",
            return_value=MagicMock(ready=True),
        ),
        patch.object(
            coordinator, "execute",
            side_effect=_execute_success(monitor, build_id),
        ),
        patch(
            f"{MODULE}.publish_successful_build",
            return_value=Path(tmp_path) / BINARY_NAME,
        ),
        patch(
            "app.services.build_engine.qemu_diagnostics."
            "plan_published_binary_qemu_test"
        ) as planner,
    ):
        result = coordinator.execute_and_publish(
            build_id, BINARY_NAME
        )

    planner.assert_not_called()
    assert result["status"] == "success"
    assert result["publication_status"] == "published"


def test_optional_qemu_planning_after_publication(tmp_path):
    monitor, coordinator, build_id = _setup(tmp_path)
    events = []

    def publish(*args, **kwargs):
        events.append("published")
        return Path(tmp_path) / BINARY_NAME

    def plan(*args, **kwargs):
        assert events == ["published"]
        assert monitor.get_session(build_id)["publication_status"] == "published"
        events.append("planned")
        return {
            "status": "ready_for_manual_review",
            "execution_allowed": False,
        }

    with (
        patch.object(
            coordinator, "preflight",
            return_value=MagicMock(ready=True),
        ),
        patch.object(
            coordinator, "execute",
            side_effect=_execute_success(monitor, build_id),
        ),
        patch(
            f"{MODULE}.publish_successful_build",
            side_effect=publish,
        ),
        patch(
            "app.services.build_engine.qemu_diagnostics."
            "plan_published_binary_qemu_test",
            side_effect=plan,
        ) as planner,
    ):
        result = coordinator.execute_and_publish(
            build_id,
            BINARY_NAME,
            qemu_diagnostics=True,
        )

    planner.assert_called_once_with(
        "vuplus4k_arm", BINARY_NAME, enabled=True
    )
    assert events == ["published", "planned"]
    assert result["status"] == "success"
    assert result["publication_status"] == "published"


def test_failed_build_never_plans_qemu(tmp_path):
    monitor, coordinator, build_id = _setup(tmp_path)

    with (
        patch.object(
            coordinator, "preflight",
            return_value=MagicMock(ready=True),
        ),
        patch.object(
            coordinator, "execute",
            side_effect=_execute_failure(monitor, build_id),
        ),
        patch(
            f"{MODULE}.publish_successful_build"
        ) as publisher,
        patch(
            "app.services.build_engine.qemu_diagnostics."
            "plan_published_binary_qemu_test"
        ) as planner,
    ):
        result = coordinator.execute_and_publish(
            build_id,
            BINARY_NAME,
            qemu_diagnostics=True,
        )

    publisher.assert_not_called()
    planner.assert_not_called()
    assert result["status"] == "failed"


def test_diagnostic_error_preserves_publication(tmp_path):
    monitor, coordinator, build_id = _setup(tmp_path)

    with (
        patch.object(
            coordinator, "preflight",
            return_value=MagicMock(ready=True),
        ),
        patch.object(
            coordinator, "execute",
            side_effect=_execute_success(monitor, build_id),
        ),
        patch(
            f"{MODULE}.publish_successful_build",
            return_value=Path(tmp_path) / BINARY_NAME,
        ),
        patch(
            "app.services.build_engine.qemu_diagnostics."
            "plan_published_binary_qemu_test",
            side_effect=ValueError("Simulierter Diagnosefehler"),
        ),
    ):
        result = coordinator.execute_and_publish(
            build_id,
            BINARY_NAME,
            qemu_diagnostics=True,
        )

    assert result["status"] == "success"
    assert result["publication_status"] == "published"
    assert result["published_binary"] == BINARY_NAME

    restored = BuildLogMonitor(tmp_path).get_session(build_id)
    assert restored["status"] == "success"
    assert restored["publication_status"] == "published"


def test_qemu_report_written(tmp_path):
    import json

    monitor, coordinator, build_id = _setup(tmp_path)

    diagnosis = {
        "status": "ready_for_manual_review",
        "execution_allowed": False,
        "reason": "passive_checks_completed",
    }

    with (
        patch.object(
            coordinator, "preflight",
            return_value=MagicMock(ready=True),
        ),
        patch.object(
            coordinator, "execute",
            side_effect=_execute_success(monitor, build_id),
        ),
        patch(
            f"{MODULE}.publish_successful_build",
            return_value=Path(tmp_path) / BINARY_NAME,
        ),
        patch(
            "app.services.build_engine.qemu_diagnostics."
            "plan_published_binary_qemu_test",
            return_value=diagnosis,
        ),
    ):
        result = coordinator.execute_and_publish(
            build_id,
            BINARY_NAME,
            qemu_diagnostics=True,
        )

    report_path = (
        tmp_path / "qemu_diagnostics" / f"{build_id}.json"
    )

    assert report_path.is_file()

    report = json.loads(report_path.read_text(encoding="utf-8"))

    assert report["build_id"] == build_id
    assert report["binary_name"] == BINARY_NAME
    assert report["toolchain_id"] == "vuplus4k_arm"
    assert report["status"] == "ready_for_manual_review"
    assert report["diagnostics"] == diagnosis
    assert report["created_at"]

    assert result["status"] == "success"
    assert result["publication_status"] == "published"


def test_qemu_error_report_written(tmp_path):
    import json

    monitor, coordinator, build_id = _setup(tmp_path)

    with (
        patch.object(
            coordinator, "preflight",
            return_value=MagicMock(ready=True),
        ),
        patch.object(
            coordinator, "execute",
            side_effect=_execute_success(monitor, build_id),
        ),
        patch(
            f"{MODULE}.publish_successful_build",
            return_value=Path(tmp_path) / BINARY_NAME,
        ),
        patch(
            "app.services.build_engine.qemu_diagnostics."
            "plan_published_binary_qemu_test",
            side_effect=ValueError("Simulierter Diagnosefehler"),
        ),
    ):
        result = coordinator.execute_and_publish(
            build_id,
            BINARY_NAME,
            qemu_diagnostics=True,
        )

    report_path = (
        tmp_path / "qemu_diagnostics" / f"{build_id}.json"
    )

    assert report_path.is_file()

    report = json.loads(report_path.read_text(encoding="utf-8"))

    assert report["status"] == "error"
    assert report["error"] == "Simulierter Diagnosefehler"

    assert result["status"] == "success"
    assert result["publication_status"] == "published"

    restored = BuildLogMonitor(tmp_path).get_session(build_id)

    assert restored["status"] == "success"
    assert restored["publication_status"] == "published"


def test_qemu_report_write_failure_preserves_publication(tmp_path):
    monitor, coordinator, build_id = _setup(tmp_path)

    from app.services.build_engine.monitor import (
        _atomic_json_write as original_write,
    )

    def selective_write(path, data):
        if Path(path).parent.name == "qemu_diagnostics":
            raise OSError("Simulierter Schreibfehler")
        return original_write(path, data)

    with (
        patch.object(
            coordinator, "preflight",
            return_value=MagicMock(ready=True),
        ),
        patch.object(
            coordinator, "execute",
            side_effect=_execute_success(monitor, build_id),
        ),
        patch(
            f"{MODULE}.publish_successful_build",
            return_value=Path(tmp_path) / BINARY_NAME,
        ),
        patch(
            "app.services.build_engine.qemu_diagnostics."
            "plan_published_binary_qemu_test",
            return_value={"status": "skip"},
        ),
        patch(
            "app.services.build_engine.monitor._atomic_json_write",
            side_effect=selective_write,
        ) as writer,
    ):
        result = coordinator.execute_and_publish(
            build_id,
            BINARY_NAME,
            qemu_diagnostics=True,
        )

    report_calls = [
        call
        for call in writer.call_args_list
        if Path(call.args[0]).parent.name == "qemu_diagnostics"
    ]

    assert len(report_calls) == 1

    assert result["status"] == "success"
    assert result["publication_status"] == "published"

    restored = BuildLogMonitor(tmp_path).get_session(build_id)

    assert restored["status"] == "success"
    assert restored["publication_status"] == "published"
