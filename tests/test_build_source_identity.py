"""Offline tests for complete Git source identity."""

from unittest.mock import Mock

import pytest

from app.services.build_engine import workspace_manager as service
from app.services.source_manager import locking
from app.services.build_engine.monitor import BuildLogMonitor

from tests.test_build_workspace_revision import (
    session,
    prepared,
    isolated_checkout_lock,
)


@pytest.mark.parametrize("length", [40, 64])
def test_full_commit_persisted(session, tmp_path, length):
    monitor, build_id = session
    commit = "a" * length

    result = monitor.assign_workspace(
        build_id,
        str(tmp_path / "workspace"),
        source_commit=commit[:8],
        source_commit_full=commit,
    )

    assert result["source_commit"] == commit[:8]
    assert result["source_commit_full"] == commit

    restored = BuildLogMonitor(monitor.log_dir)

    assert restored.get_session(build_id)[
        "source_commit_full"
    ] == commit


@pytest.mark.parametrize(
    "commit",
    [
        "",
        "a" * 8,
        "a" * 39,
        "a" * 41,
        "a" * 63,
        "a" * 65,
        "A" * 40,
        "z" * 40,
        "b" * 40,
        True,
        123456,
    ],
)
def test_invalid_full_commit(session, tmp_path, commit):
    monitor, build_id = session

    with pytest.raises(ValueError):
        monitor.assign_workspace(
            build_id,
            str(tmp_path / "workspace"),
            source_commit="aaaaaaaa",
            source_commit_full=commit,
        )

    result = monitor.get_session(build_id)

    assert result["source_commit_full"] is None
    assert result["workspace_path"] is None


def test_full_commit_rollback(session, tmp_path, monkeypatch):
    monitor, build_id = session

    monkeypatch.setattr(
        monitor,
        "_save",
        Mock(side_effect=OSError("storage failure")),
    )

    with pytest.raises(OSError):
        monitor.assign_workspace(
            build_id,
            str(tmp_path / "workspace"),
            source_commit="aaaaaaaa",
            source_commit_full="a" * 40,
        )

    result = monitor.get_session(build_id)

    assert result["source_commit"] is None
    assert result["source_commit_full"] is None
    assert result["workspace_path"] is None


def test_workspace_stores_full_commit(prepared, monkeypatch):
    monitor, build_id, manager = prepared
    commit = "efe064ec" + "a" * 32

    monkeypatch.setattr(
        service,
        "get_git_head_commit",
        Mock(return_value=commit),
    )

    result = manager.prepare(build_id)

    assert result["source_commit"] == "efe064ec"
    assert result["source_commit_full"] == commit


def test_same_short_hash_different_full_hash(
    prepared, monkeypatch
):
    monitor, build_id, manager = prepared

    monkeypatch.setattr(
        service,
        "get_git_head_commit",
        Mock(side_effect=[
            "efe064ec" + "a" * 32,
            "efe064ec" + "b" * 32,
        ]),
    )

    with pytest.raises(ValueError, match="Source commit changed"):
        manager.prepare(build_id)

    assert monitor.get_session(build_id)[
        "workspace_path"
    ] is None


def test_checkout_lock_blocks_preparation(
    prepared, monkeypatch
):
    monitor, build_id, manager = prepared

    reader = Mock()
    monkeypatch.setattr(
        service, "get_git_head_commit", reader
    )

    with locking.managed_checkout_lock():
        with pytest.raises(ValueError, match="busy"):
            manager.prepare(build_id)

    reader.assert_not_called()

    service.prepare_build_workspace.assert_not_called()

    assert monitor.get_session(build_id)[
        "workspace_path"
    ] is None


def test_lock_held_during_copy(prepared, monkeypatch):
    monitor, build_id, manager = prepared

    monkeypatch.setattr(
        service,
        "get_git_head_commit",
        Mock(return_value="a" * 40),
    )

    original = service.prepare_build_workspace

    def copy_under_lock(*args, **kwargs):
        with pytest.raises(locking.SourceLockError):
            with locking.managed_checkout_lock():
                pytest.fail("Checkout lock unexpectedly available")

        return original(*args, **kwargs)

    monkeypatch.setattr(
        service,
        "prepare_build_workspace",
        copy_under_lock,
    )

    manager.prepare(build_id)

    with locking.managed_checkout_lock():
        pass


def test_lock_released_after_failure(prepared, monkeypatch):
    monitor, build_id, manager = prepared

    monkeypatch.setattr(
        service,
        "get_git_head_commit",
        Mock(side_effect=ValueError("Git read failed")),
    )

    with pytest.raises(ValueError, match="Git read failed"):
        manager.prepare(build_id)

    with locking.managed_checkout_lock():
        pass


def test_local_source_has_no_git_identity(prepared, monkeypatch):
    monitor, build_id, manager = prepared

    root = service.resolve_build_source("test-source")
    (root / ".git").rmdir()

    reader = Mock()
    monkeypatch.setattr(
        service, "get_git_head_commit", reader
    )

    result = manager.prepare(build_id)

    assert result["source_commit"] is None
    assert result["source_commit_full"] is None

    reader.assert_not_called()
