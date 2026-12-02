"""Offline tests for persisted source fingerprints."""

import json
from unittest.mock import Mock

import pytest

from app.services.build_engine import workspace
from app.services.build_engine import workspace_manager
from app.services.build_engine.monitor import BuildLogMonitor
from app.services.build_engine.source_fingerprint import (
    fingerprint_source_tree,
)
from app.services.source_manager import locking


@pytest.fixture
def environment(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()

    (source / "oscam.c").write_bytes(b"original")
    (source / "config.h").write_bytes(b"#define WEBIF 1")

    root = tmp_path / "workspaces"

    monkeypatch.setattr(
        workspace_manager.config, "WORKSPACE_DIR", root
    )

    monkeypatch.setattr(
        locking, "SOURCE_DIR", tmp_path / "managed"
    )

    monkeypatch.setattr(
        workspace_manager,
        "resolve_build_source",
        lambda source_id: source,
    )

    monitor = BuildLogMonitor(tmp_path / "logs")

    build_id = monitor.create_session(
        "Fingerprint Test",
        toolchain="native",
        source_id="test-source",
    )["build_id"]

    manager = workspace_manager.BuildWorkspaceManager(
        monitor
    )

    return monitor, build_id, manager, source, root


def test_verified_fingerprint_callback(environment):
    monitor, build_id, manager, source, root = environment

    captured = []

    result = workspace.prepare_build_workspace(
        build_id,
        source,
        workspace_dir=root,
        on_verified=captured.append,
    )

    assert captured == [fingerprint_source_tree(source)]
    assert captured[0] == fingerprint_source_tree(result)


def test_no_callback_on_mismatch(environment, monkeypatch):
    monitor, build_id, manager, source, root = environment

    original = workspace._copy_source_safely
    captured = Mock()

    def modified(source, staging):
        original(source, staging)
        (staging / "oscam.c").write_bytes(b"changed")

    monkeypatch.setattr(
        workspace, "_copy_source_safely", modified
    )

    with pytest.raises(workspace.BuildWorkspaceError):
        workspace.prepare_build_workspace(
            build_id,
            source,
            workspace_dir=root,
            on_verified=captured,
        )

    captured.assert_not_called()
    assert not (root / build_id).exists()


def test_local_source_fingerprint(environment):
    monitor, build_id, manager, source, root = environment

    result = manager.prepare(build_id)

    assert result["source_sha256"] == fingerprint_source_tree(
        source
    )

    assert result["source_commit"] is None
    assert result["source_commit_full"] is None


def test_git_and_fingerprint(environment, monkeypatch):
    monitor, build_id, manager, source, root = environment

    (source / ".git").mkdir()

    monkeypatch.setattr(
        workspace_manager,
        "get_git_head_commit",
        Mock(return_value="a" * 40),
    )

    result = manager.prepare(build_id)

    assert result["source_commit"] == "a" * 8
    assert result["source_commit_full"] == "a" * 40
    assert result["source_sha256"] == fingerprint_source_tree(
        source
    )


def test_fingerprint_persisted(environment):
    monitor, build_id, manager, source, root = environment

    result = manager.prepare(build_id)

    metadata = json.loads(
        (monitor.log_dir / "builds" / build_id / "build.json")
        .read_text(encoding="utf-8")
    )

    assert metadata["source_sha256"] == result["source_sha256"]


def test_fingerprint_restored(environment):
    monitor, build_id, manager, source, root = environment

    result = manager.prepare(build_id)

    restored = BuildLogMonitor(monitor.log_dir)

    assert restored.get_session(build_id)[
        "source_sha256"
    ] == result["source_sha256"]


def test_original_identity_survives_modification(environment):
    monitor, build_id, manager, source, root = environment

    result = manager.prepare(build_id)
    original = result["source_sha256"]

    (root / build_id / "oscam.c").write_bytes(b"patched")

    assert fingerprint_source_tree(root / build_id) != original

    assert monitor.get_session(build_id)[
        "source_sha256"
    ] == original


@pytest.mark.parametrize(
    "value",
    [
        "",
        "a" * 8,
        "a" * 40,
        "a" * 63,
        "a" * 65,
        "A" * 64,
        "z" * 64,
        True,
        123456,
        [],
    ],
)
def test_invalid_fingerprint(environment, value):
    monitor, build_id, manager, source, root = environment

    with pytest.raises(ValueError, match="SHA-256"):
        monitor.assign_workspace(
            build_id,
            str(root / build_id),
            source_sha256=value,
        )

    result = monitor.get_session(build_id)

    assert result["source_sha256"] is None
    assert result["workspace_path"] is None


def test_fingerprint_rollback(environment, monkeypatch):
    monitor, build_id, manager, source, root = environment

    monkeypatch.setattr(
        monitor,
        "_save",
        Mock(side_effect=OSError("storage failure")),
    )

    with pytest.raises(OSError):
        monitor.assign_workspace(
            build_id,
            str(root / build_id),
            source_sha256="a" * 64,
        )

    result = monitor.get_session(build_id)

    assert result["source_sha256"] is None
    assert result["workspace_path"] is None


def test_legacy_metadata_without_fingerprint(environment):
    monitor, build_id, manager, source, root = environment

    manager.prepare(build_id)

    path = (
        monitor.log_dir / "builds" / build_id / "build.json"
    )

    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("source_sha256")

    path.write_text(json.dumps(data), encoding="utf-8")

    restored = BuildLogMonitor(monitor.log_dir)

    assert restored.get_session(build_id)[
        "source_sha256"
    ] is None


@pytest.mark.parametrize("value", ["invalid", True, "A" * 64])
def test_corrupted_fingerprint_metadata(environment, value):
    monitor, build_id, manager, source, root = environment

    manager.prepare(build_id)

    path = (
        monitor.log_dir / "builds" / build_id / "build.json"
    )

    data = json.loads(path.read_text(encoding="utf-8"))
    data["source_sha256"] = value

    path.write_text(json.dumps(data), encoding="utf-8")

    restored = BuildLogMonitor(monitor.log_dir)

    with pytest.raises(KeyError):
        restored.get_session(build_id)
