"""Offline tests for failed workspace preparation cleanup."""

from unittest.mock import Mock

import pytest

from app.services.build_engine import workspace_manager
from app.services.source_manager import locking

from tests.test_build_fingerprint_persistence import (
    environment,
)


def test_storage_failure_removes_workspace(
    environment, monkeypatch
):
    monitor, build_id, manager, source, root = environment

    monkeypatch.setattr(
        monitor,
        "_save",
        Mock(side_effect=OSError("storage failure")),
    )

    with pytest.raises(OSError, match="storage failure"):
        manager.prepare(build_id)

    assert not (root / build_id).exists()
    assert (source / "oscam.c").read_bytes() == b"original"

    assert monitor.get_session(build_id)[
        "workspace_path"
    ] is None


def test_commit_change_removes_workspace(
    environment, monkeypatch
):
    monitor, build_id, manager, source, root = environment

    (source / ".git").mkdir()

    monkeypatch.setattr(
        workspace_manager,
        "get_git_head_commit",
        Mock(side_effect=["a" * 40, "b" * 40]),
    )

    with pytest.raises(ValueError, match="Source commit changed"):
        manager.prepare(build_id)

    assert not (root / build_id).exists()
    assert (source / ".git").is_dir()


def test_second_git_read_failure_removes_workspace(
    environment, monkeypatch
):
    monitor, build_id, manager, source, root = environment

    (source / ".git").mkdir()

    monkeypatch.setattr(
        workspace_manager,
        "get_git_head_commit",
        Mock(side_effect=[
            "a" * 40,
            ValueError("Git read failed"),
        ]),
    )

    with pytest.raises(ValueError, match="Git read failed"):
        manager.prepare(build_id)

    assert not (root / build_id).exists()


def test_retry_after_storage_failure(
    environment, monkeypatch
):
    monitor, build_id, manager, source, root = environment

    with monkeypatch.context() as patch:
        patch.setattr(
            monitor,
            "_save",
            Mock(side_effect=OSError("storage failure")),
        )

        with pytest.raises(OSError):
            manager.prepare(build_id)

    result = manager.prepare(build_id)

    assert result["source_sha256"]
    assert (root / build_id).is_dir()


def test_existing_workspace_preserved(environment):
    monitor, build_id, manager, source, root = environment

    target = root / build_id
    target.mkdir(parents=True)

    marker = target / "existing.txt"
    marker.write_bytes(b"preserve")

    with pytest.raises(Exception, match="existiert bereits"):
        manager.prepare(build_id)

    assert marker.read_bytes() == b"preserve"


def test_wrong_identity_refused(environment):
    monitor, build_id, manager, source, root = environment

    target = root / build_id
    target.mkdir(parents=True)

    assert not workspace_manager._cleanup_unassigned_workspace(
        target, build_id, (-1, -1)
    )

    assert target.is_dir()


def test_original_source_cleanup_refused(environment):
    monitor, build_id, manager, source, root = environment

    info = source.stat()

    assert not workspace_manager._cleanup_unassigned_workspace(
        source,
        build_id,
        (info.st_dev, info.st_ino),
    )

    assert (source / "oscam.c").exists()


def test_symlink_cleanup_refused(environment):
    monitor, build_id, manager, source, root = environment

    root.mkdir()
    target = root / build_id
    target.symlink_to(source, target_is_directory=True)

    info = source.stat()

    assert not workspace_manager._cleanup_unassigned_workspace(
        target,
        build_id,
        (info.st_dev, info.st_ino),
    )

    assert target.is_symlink()
    assert (source / "oscam.c").exists()


def test_assigned_workspace_preserved(
    environment, monkeypatch
):
    monitor, build_id, manager, source, root = environment

    original = monitor.assign_workspace

    def assigned_then_failed(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("failure after assignment")

    monkeypatch.setattr(
        monitor,
        "assign_workspace",
        assigned_then_failed,
    )

    with pytest.raises(RuntimeError, match="after assignment"):
        manager.prepare(build_id)

    assert (root / build_id).is_dir()

    assert monitor.get_session(build_id)[
        "workspace_path"
    ] == str(root / build_id)


def test_cleanup_failure_preserves_original_error(
    environment, monkeypatch
):
    monitor, build_id, manager, source, root = environment

    monkeypatch.setattr(
        monitor,
        "_save",
        Mock(side_effect=OSError("storage failure")),
    )

    monkeypatch.setattr(
        workspace_manager,
        "_cleanup_unassigned_workspace",
        Mock(side_effect=OSError("cleanup failure")),
    )

    with pytest.raises(OSError, match="storage failure") as error:
        manager.prepare(build_id)

    assert any(
        "cleanup failure" in note
        for note in error.value.__notes__
    )


def test_lock_released_after_cleanup(
    environment, monkeypatch
):
    monitor, build_id, manager, source, root = environment

    monkeypatch.setattr(
        monitor,
        "_save",
        Mock(side_effect=OSError("storage failure")),
    )

    with pytest.raises(OSError):
        manager.prepare(build_id)

    with locking.managed_checkout_lock():
        pass
