"""Persistent patch backup binding tests."""

import json
import pytest

from app.services.build_engine.monitor import (
    BuildLogMonitor,
)

BACKUP_ID = "a" * 64
OTHER_ID = "b" * 64


@pytest.fixture
def prepared(tmp_path):
    monitor = BuildLogMonitor(tmp_path / "logs")

    session = monitor.create_session(
        "Patch backup test",
        toolchain="native",
        source_id="test-oscam",
    )

    build_id = session["build_id"]

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    monitor.assign_workspace(
        build_id,
        str(workspace),
        source_sha256="c" * 64,
    )

    return monitor, build_id


def test_default_without_backup(prepared):
    monitor, build_id = prepared

    assert monitor.get_session(
        build_id
    )["patch_backup_id"] is None


def test_assign_backup(prepared):
    monitor, build_id = prepared

    result = monitor.assign_patch_backup(
        build_id, BACKUP_ID
    )

    assert result["patch_backup_id"] == BACKUP_ID


def test_persisted_metadata(prepared):
    monitor, build_id = prepared

    monitor.assign_patch_backup(
        build_id, BACKUP_ID
    )

    path = monitor.log_dir / "builds" / build_id / "build.json"

    data = json.loads(path.read_text())

    assert data["patch_backup_id"] == BACKUP_ID


def test_restart_preserves_backup(prepared):
    monitor, build_id = prepared

    monitor.assign_patch_backup(
        build_id, BACKUP_ID
    )

    restarted = BuildLogMonitor(monitor.log_dir)
    result = restarted.get_session(build_id)

    assert result["patch_backup_id"] == BACKUP_ID
    assert result["status"] == "interrupted"


def test_same_backup_allowed(prepared):
    monitor, build_id = prepared

    monitor.assign_patch_backup(
        build_id, BACKUP_ID
    )

    result = monitor.assign_patch_backup(
        build_id, BACKUP_ID
    )

    assert result["patch_backup_id"] == BACKUP_ID


def test_replacement_rejected(prepared):
    monitor, build_id = prepared

    monitor.assign_patch_backup(
        build_id, BACKUP_ID
    )

    with pytest.raises(ValueError):
        monitor.assign_patch_backup(
            build_id, OTHER_ID
        )

    assert monitor.get_session(
        build_id
    )["patch_backup_id"] == BACKUP_ID


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        True,
        123,
        "",
        "a" * 63,
        "a" * 65,
        "A" * 64,
        "../backup",
    ],
)
def test_invalid_backup_id(prepared, invalid):
    monitor, build_id = prepared

    with pytest.raises(ValueError):
        monitor.assign_patch_backup(
            build_id, invalid
        )

    assert monitor.get_session(
        build_id
    )["patch_backup_id"] is None


def test_unprepared_workspace(tmp_path):
    monitor = BuildLogMonitor(tmp_path / "logs")

    session = monitor.create_session(
        "Unprepared",
        source_id="test-oscam",
    )

    with pytest.raises(ValueError):
        monitor.assign_patch_backup(
            session["build_id"], BACKUP_ID
        )


def test_finished_build_rejected(prepared):
    monitor, build_id = prepared

    monitor.finish(build_id, success=True)

    with pytest.raises(ValueError):
        monitor.assign_patch_backup(
            build_id, BACKUP_ID
        )


def test_unknown_build(prepared):
    monitor, _ = prepared

    with pytest.raises(KeyError):
        monitor.assign_patch_backup(
            "0" * 32, BACKUP_ID
        )


def test_save_failure_rolls_back(
    prepared, monkeypatch
):
    monitor, build_id = prepared

    def fail(*args, **kwargs):
        raise OSError("Simulated storage failure")

    monkeypatch.setattr(monitor, "_save", fail)

    with pytest.raises(OSError):
        monitor.assign_patch_backup(
            build_id, BACKUP_ID
        )

    assert monitor.get_session(
        build_id
    )["patch_backup_id"] is None


def test_legacy_metadata(prepared):
    monitor, build_id = prepared

    path = monitor.log_dir / "builds" / build_id / "build.json"

    data = json.loads(path.read_text())
    data.pop("patch_backup_id")
    path.write_text(json.dumps(data))

    restarted = BuildLogMonitor(monitor.log_dir)

    assert restarted.get_session(
        build_id
    )["patch_backup_id"] is None


def test_corrupted_metadata_rejected(prepared):
    monitor, build_id = prepared

    path = monitor.log_dir / "builds" / build_id / "build.json"

    data = json.loads(path.read_text())
    data["patch_backup_id"] = "../invalid"
    path.write_text(json.dumps(data))

    restarted = BuildLogMonitor(monitor.log_dir)

    with pytest.raises(KeyError):
        restarted.get_session(build_id)
