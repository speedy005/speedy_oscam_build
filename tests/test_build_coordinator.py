"""Tests for the build coordinator's preparation stage."""

import pytest

from app.services.build_engine import coordinator
from app.services.build_engine.monitor import BuildLogMonitor
from app.services.build_engine.preflight import BuildPreflightResult


def test_coordinator_rejects_failed_preflight(tmp_path, monkeypatch):
    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Failed Preflight",
        source_id="oscam-main",
        toolchain="missing-toolchain",
    )["build_id"]

    monkeypatch.setattr(
        coordinator,
        "check_build_preflight",
        lambda **kwargs: BuildPreflightResult(
            ready=False,
            source_id=kwargs["source_id"],
            toolchain_id=kwargs["toolchain_id"],
            errors=("Toolchain nicht bereit.",),
        ),
    )

    def must_not_prepare(_build_id):
        raise AssertionError("Workspace preparation must not run.")

    manager = coordinator.BuildCoordinator(monitor)
    monkeypatch.setattr(manager.workspaces, "prepare", must_not_prepare)

    with pytest.raises(ValueError, match="Toolchain nicht bereit"):
        manager.prepare(build_id)

    assert monitor.get_session(build_id)["workspace_path"] is None


def test_coordinator_prepares_after_successful_preflight(
    tmp_path, monkeypatch
):
    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Ready Preflight",
        source_id="oscam-main",
        toolchain="test-toolchain",
    )["build_id"]

    calls = []

    def fake_preflight(**kwargs):
        calls.append(("preflight", kwargs))
        return BuildPreflightResult(
            ready=True,
            source_id=kwargs["source_id"],
            toolchain_id=kwargs["toolchain_id"],
            errors=(),
        )

    monkeypatch.setattr(
        coordinator, "check_build_preflight", fake_preflight
    )

    manager = coordinator.BuildCoordinator(monitor)

    def fake_prepare(requested_id):
        calls.append(("prepare", requested_id))
        return {"build_id": requested_id, "workspace_path": "test-only"}

    monkeypatch.setattr(manager.workspaces, "prepare", fake_prepare)

    result = manager.prepare(build_id)

    assert result["build_id"] == build_id
    assert [call[0] for call in calls] == ["preflight", "prepare"]


def test_coordinator_rejects_finished_session(tmp_path, monkeypatch):
    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Finished Build",
        source_id="oscam-main",
    )["build_id"]

    monitor.finish(build_id, success=False, message="Finished.")

    manager = coordinator.BuildCoordinator(monitor)

    def must_not_check(**kwargs):
        raise AssertionError("Preflight must not run.")

    monkeypatch.setattr(
        coordinator, "check_build_preflight", must_not_check
    )

    with pytest.raises(ValueError, match="not running"):
        manager.prepare(build_id)



def test_coordinator_execute_uses_managed_runner(tmp_path, monkeypatch):
    from app.core import config
    import sys

    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(config, "WORKSPACE_DIR", root)

    # Keep branding preferences and backups inside this test.
    profiles = tmp_path / "profiles"
    profiles.mkdir()

    monkeypatch.setattr(config, "PROFILE_DIR", profiles)
    monkeypatch.setattr(
        config, "BACKUP_DIR", tmp_path / "backups"
    )

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Coordinator Execute", toolchain="native", source_id="oscam-main"
    )["build_id"]

    workspace = root / build_id
    workspace.mkdir()
    (workspace / "config.h").write_text("/* Synthetic OSCam test configuration */\n", encoding="utf-8")
    (workspace / "marker.txt").write_text(
        "COORDINATOR_WORKSPACE", encoding="utf-8"
    )
    monitor.assign_workspace(build_id, str(workspace))

    manager = coordinator.BuildCoordinator(monitor)

    result = manager.execute(
        build_id,
        [
            sys.executable,
            "-c",
            "from pathlib import Path; "
            "print(Path('marker.txt').read_text())",
        ],
    )

    assert result["status"] == "success"
    assert "COORDINATOR_WORKSPACE" in monitor.read_log(build_id)


def test_coordinator_execute_rejects_unprepared_workspace(tmp_path):
    import sys

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Unprepared Execute", toolchain="native", source_id="oscam-main"
    )["build_id"]

    manager = coordinator.BuildCoordinator(monitor)

    with pytest.raises(ValueError, match="not been prepared"):
        manager.execute(
            build_id,
            [sys.executable, "-c", "print('SHOULD_NOT_RUN')"],
        )

    assert "SHOULD_NOT_RUN" not in monitor.read_log(build_id)


def test_coordinator_execute_passes_timeout(tmp_path, monkeypatch):
    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Timeout Forwarding", toolchain="native", source_id="oscam-main"
    )["build_id"]

    from app.core import config

    root = tmp_path / "workspaces"
    workspace = root / build_id
    workspace.mkdir(parents=True)
    (workspace / "config.h").write_text("/* Synthetic OSCam test configuration */\n", encoding="utf-8")

    profiles = tmp_path / "profiles"
    profiles.mkdir()

    monkeypatch.setattr(config, "WORKSPACE_DIR", root)
    monkeypatch.setattr(config, "PROFILE_DIR", profiles)
    monkeypatch.setattr(
        config, "BACKUP_DIR", tmp_path / "backups"
    )

    monitor.assign_workspace(build_id, str(workspace))

    manager = coordinator.BuildCoordinator(monitor)
    received = {}

    def fake_run_managed(requested_id, command, *, timeout_seconds=None):
        received["build_id"] = requested_id
        received["command"] = command
        received["timeout"] = timeout_seconds
        return {"status": "success"}

    monkeypatch.setattr(
        manager.runner, "run_managed", fake_run_managed
    )

    result = manager.execute(
        build_id,
        ["harmless-test-command"],
        timeout_seconds=12.5,
    )

    assert result["status"] == "success"
    assert received == {
        "build_id": build_id,
        "command": ["harmless-test-command"],
        "timeout": 12.5,
    }



def test_coordinator_execute_rejects_finished_session(tmp_path, monkeypatch):
    """A completed build must never start another managed process."""
    import sys

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Finished Execute",
        source_id="oscam-main",
    )["build_id"]

    monitor.assign_workspace(build_id, "/test-only/workspace")
    monitor.finish(build_id, success=True, message="Already finished.")

    manager = coordinator.BuildCoordinator(monitor)

    def must_not_run(*args, **kwargs):
        raise AssertionError("Managed runner must not be called.")

    monkeypatch.setattr(
        manager.runner,
        "run_managed",
        must_not_run,
    )

    with pytest.raises(ValueError, match="not running"):
        manager.execute(
            build_id,
            [sys.executable, "-c", "print('SHOULD_NOT_RUN')"],
        )

    assert monitor.get_session(build_id)["status"] == "success"
    assert "SHOULD_NOT_RUN" not in monitor.read_log(build_id)



def test_coordinator_complete_preparation_and_execution(
    tmp_path, monkeypatch
):
    """Preflight, workspace preparation and managed execution work together."""
    import sys

    from app.core import config
    from app.services.build_engine import workspace_manager

    source = tmp_path / "fake-source"
    source.mkdir()
    (source / "config.h").write_text("/* Synthetic OSCam test configuration */\n", encoding="utf-8")

    (source / "Makefile").write_text(
        "all:\\n\\t@echo test-only\\n",
        encoding="utf-8",
    )
    (source / "marker.txt").write_text(
        "ISOLATED_SOURCE_CONTENT",
        encoding="utf-8",
    )

    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    monkeypatch.setattr(config, "WORKSPACE_DIR", workspace_root)

    # Keep branding preferences and backups inside this test.
    profiles = tmp_path / "profiles"
    profiles.mkdir()

    monkeypatch.setattr(config, "PROFILE_DIR", profiles)

    # Exercise the real toolchain lock in an isolated directory.
    toolchains = tmp_path / "toolchains"
    toolchains.mkdir(mode=0o700)

    monkeypatch.setattr(config, "TOOLCHAIN_DIR", toolchains)
    monkeypatch.setattr(
        config, "BACKUP_DIR", tmp_path / "backups"
    )

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Complete Coordinator Flow",
        source_id="fake-source",
        toolchain="fake-toolchain",
    )["build_id"]

    def fake_preflight(**kwargs):
        return BuildPreflightResult(
            ready=True,
            source_id=kwargs["source_id"],
            toolchain_id=kwargs["toolchain_id"],
            errors=(),
        )

    monkeypatch.setattr(
        coordinator,
        "check_build_preflight",
        fake_preflight,
    )
    monkeypatch.setattr(
        workspace_manager,
        "resolve_build_source",
        lambda source_id: source,
    )

    manager = coordinator.BuildCoordinator(monitor)

    prepared = manager.prepare(build_id)

    workspace = workspace_root / build_id

    assert workspace.is_dir()
    assert prepared["workspace_path"] == str(workspace)
    assert (workspace / "marker.txt").read_text(
        encoding="utf-8"
    ) == "ISOLATED_SOURCE_CONTENT"

    result = manager.execute(
        build_id,
        [
            sys.executable,
            "-c",
            "from pathlib import Path; "
            "print(Path('marker.txt').read_text())",
        ],
    )

    assert result["status"] == "success"
    assert "ISOLATED_SOURCE_CONTENT" in monitor.read_log(build_id)

    # The original source must remain untouched.
    assert (source / "marker.txt").read_text(
        encoding="utf-8"
    ) == "ISOLATED_SOURCE_CONTENT"
    assert monitor.get_session(build_id)["workspace_path"] == str(workspace)



def test_coordinator_prepare_failure_finishes_session(
    tmp_path, monkeypatch
):
    """A failed workspace preparation must not leave a running session."""
    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Preparation Failure",
        source_id="fake-source",
        toolchain="fake-toolchain",
    )["build_id"]

    monkeypatch.setattr(
        coordinator,
        "check_build_preflight",
        lambda **kwargs: BuildPreflightResult(
            ready=True,
            source_id=kwargs["source_id"],
            toolchain_id=kwargs["toolchain_id"],
            errors=(),
        ),
    )

    manager = coordinator.BuildCoordinator(monitor)

    def failing_prepare(_build_id):
        raise OSError("Simulierter Kopierfehler")

    monkeypatch.setattr(
        manager.workspaces,
        "prepare",
        failing_prepare,
    )

    with pytest.raises(OSError, match="Simulierter Kopierfehler"):
        manager.prepare(build_id)

    session = monitor.get_session(build_id)

    assert session["status"] != "running"
    assert session["workspace_path"] is None


def test_binary_name_uses_config_options(tmp_path, monkeypatch):
    from app.services.build_engine import coordinator as module
    from app.services.build_engine import workspace_manager
    from app.services.build_engine.monitor import BuildLogMonitor

    source = tmp_path / "source"
    source.mkdir()
    (source / "globals.h").write_text(
        '#define CS_VERSION "source-version"\n',
        encoding="utf-8",
    )
    (source / "config.h").write_text(
        "//#define WEBIF 1\n",
        encoding="utf-8",
    )

    root = tmp_path / "workspaces"
    monkeypatch.setattr(workspace_manager.config, "WORKSPACE_DIR", root)
    monkeypatch.setattr(
        module,
        "resolve_build_source",
        lambda source_id: source,
    )
    monkeypatch.setattr(
        module,
        "read_oscam_version",
        lambda source_path: {
            "revision": "source-version",
            "commit": "efe064ec",
        },
    )

    monitor = BuildLogMonitor(tmp_path / "logs")
    session = monitor.create_session(
        "Workspace Naming Test",
        source_id="test-source",
        toolchain="vuplus4k_arm",
    )
    build_id = session["build_id"]

    workspace = root / build_id
    workspace.mkdir(parents=True)
    (workspace / "globals.h").write_text(
        '#define CS_VERSION "2.26.11-11991"\n',
        encoding="utf-8",
    )
    (workspace / "config.h").write_text(
        "#define WEBIF 1\n"
        "#define HAVE_DVBAPI 1\n"
        "#define CARDREADER_GXAPI 1\n"
        "#define WITH_EMU 1\n"
        "//#define IPV6SUPPORT 1\n",
        encoding="utf-8",
    )

    monitor.assign_workspace(
        build_id,
        str(workspace),
        source_commit="efe064ec",
    )

    def reject_live_source(*args, **kwargs):
        raise AssertionError(
            "Live source must not be accessed."
        )

    monkeypatch.setattr(
        module,
        "resolve_build_source",
        reject_live_source,
    )

    monkeypatch.setattr(
        module,
        "read_oscam_version",
        reject_live_source,
    )

    result = module.BuildCoordinator(monitor).binary_name(build_id)

    assert result == (
        "oscam-2.26.11-11991@efe064ec-"
        "vuplus4k_arm-webif-gxapi-emu"
    )
