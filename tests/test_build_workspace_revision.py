"""Offline tests for persisted workspace source identity."""

from unittest.mock import Mock
import json

import pytest

from app.services.build_engine.monitor import (
    BuildLogMonitor,
)

from app.services.build_engine import (
    workspace_manager as service,
)


@pytest.fixture
def session(tmp_path):
    monitor = BuildLogMonitor(
        tmp_path / "logs"
    )

    data = monitor.create_session(
        "Revision test",
        toolchain="native",
        source_id="test-source",
    )

    return monitor, data["build_id"]


def test_commit_persisted(session, tmp_path):
    monitor, build_id = session

    result = monitor.assign_workspace(
        build_id,
        str(tmp_path / "workspace"),
        source_commit="efe064ec",
    )

    assert result["source_commit"] == "efe064ec"

    data = json.loads(
        (monitor.log_dir / "builds"
         / build_id / "build.json").read_text()
    )

    assert data["source_commit"] == "efe064ec"


def test_commit_survives_restart(
    session, tmp_path
):
    monitor, build_id = session

    monitor.assign_workspace(
        build_id,
        str(tmp_path / "workspace"),
        source_commit="efe064ec",
    )

    restored = BuildLogMonitor(
        monitor.log_dir
    )

    assert restored.get_session(build_id)[
        "source_commit"
    ] == "efe064ec"


def test_commit_cannot_be_reassigned(
    session, tmp_path
):
    monitor, build_id = session

    monitor.assign_workspace(
        build_id,
        str(tmp_path / "workspace"),
        source_commit="efe064ec",
    )

    with pytest.raises(ValueError):
        monitor.assign_workspace(
            build_id,
            str(tmp_path / "other"),
            source_commit="1234abcd",
        )

    assert monitor.get_session(build_id)[
        "source_commit"
    ] == "efe064ec"


@pytest.mark.parametrize(
    "commit",
    [
        "",
        "invalid",
        "../abcde",
        "EFE064EC",
        "a" * 40,
        12345678,
        True,
    ],
)
def test_invalid_commit_rejected(
    session, tmp_path, commit
):
    monitor, build_id = session

    with pytest.raises(ValueError):
        monitor.assign_workspace(
            build_id,
            str(tmp_path / "workspace"),
            source_commit=commit,
        )

    result = monitor.get_session(build_id)

    assert result["workspace_path"] is None
    assert result["source_commit"] is None


def test_non_git_source_allowed(
    session, tmp_path
):
    monitor, build_id = session

    result = monitor.assign_workspace(
        build_id,
        str(tmp_path / "workspace"),
    )

    assert result["source_commit"] is None


def test_storage_failure_rolls_back(
    session, tmp_path, monkeypatch
):
    monitor, build_id = session

    monkeypatch.setattr(
        monitor,
        "_save",
        Mock(side_effect=OSError("test failure")),
    )

    with pytest.raises(OSError):
        monitor.assign_workspace(
            build_id,
            str(tmp_path / "workspace"),
            source_commit="efe064ec",
        )

    result = monitor.get_session(build_id)

    assert result["source_commit"] is None
    assert result["workspace_path"] is None


@pytest.fixture
def prepared(
    session, tmp_path, monkeypatch
):
    monitor, build_id = session

    source = tmp_path / "source"
    source.mkdir()
    (source / ".git").mkdir()

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    monkeypatch.setattr(
        service,
        "resolve_build_source",
        Mock(return_value=source),
    )

    monkeypatch.setattr(
        service,
        "prepare_build_workspace",
        Mock(return_value=workspace),
    )

    return (
        monitor,
        build_id,
        service.BuildWorkspaceManager(monitor),
    )


def test_workspace_captures_commit(
    prepared, monkeypatch
):
    monitor, build_id, manager = prepared

    monkeypatch.setattr(
        service,
        "get_git_head_commit",
        Mock(return_value="efe064ec" + "a" * 32),
    )

    result = manager.prepare(build_id)

    assert result["source_commit"] == "efe064ec"


def test_changed_commit_rejected(
    prepared, monkeypatch
):
    monitor, build_id, manager = prepared

    monkeypatch.setattr(
        service,
        "get_git_head_commit",
        Mock(side_effect=[
            "efe064ec" + "a" * 32,
            "1234abcd" + "b" * 32,
        ]),
    )

    with pytest.raises(
        ValueError,
        match="Source commit changed",
    ):
        manager.prepare(build_id)

    result = monitor.get_session(build_id)

    assert result["workspace_path"] is None
    assert result["source_commit"] is None


@pytest.fixture(autouse=True)
def isolated_checkout_lock(tmp_path, monkeypatch):
    from app.services.source_manager import locking

    monkeypatch.setattr(
        locking,
        "SOURCE_DIR",
        tmp_path / "managed-sources",
    )
