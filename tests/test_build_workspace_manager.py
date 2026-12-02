import pytest

from app.services.build_engine.monitor import BuildLogMonitor
from app.services.build_engine import workspace_manager


def test_prepare_assigns_workspace_and_preserves_source(
    tmp_path, monkeypatch
):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:")
    (source / "oscam.c").write_text("original")

    root = tmp_path / "workspaces"
    monkeypatch.setattr(workspace_manager.config, "WORKSPACE_DIR", root)
    monkeypatch.setattr(
        workspace_manager,
        "resolve_build_source",
        lambda source_id: source,
    )

    monitor = BuildLogMonitor(tmp_path / "logs")
    session = monitor.create_session(
        "Workspace Test", source_id="oscam-main"
    )

    manager = workspace_manager.BuildWorkspaceManager(monitor)
    result = manager.prepare(session["build_id"])

    assert result["workspace_path"] == str(root / session["build_id"])
    assert (root / session["build_id"] / "oscam.c").read_text() == "original"

    (root / session["build_id"] / "oscam.c").write_text("changed")
    assert (source / "oscam.c").read_text() == "original"

    restored = BuildLogMonitor(tmp_path / "logs")
    assert (
        restored.get_session(session["build_id"])["workspace_path"]
        == str(root / session["build_id"])
    )


def test_missing_source_id_rejected(tmp_path):
    monitor = BuildLogMonitor(tmp_path / "logs")
    session = monitor.create_session("No Source")

    manager = workspace_manager.BuildWorkspaceManager(monitor)

    with pytest.raises(ValueError, match="no source ID"):
        manager.prepare(session["build_id"])


def test_duplicate_preparation_rejected(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:")

    monkeypatch.setattr(
        workspace_manager.config,
        "WORKSPACE_DIR",
        tmp_path / "workspaces",
    )
    monkeypatch.setattr(
        workspace_manager,
        "resolve_build_source",
        lambda source_id: source,
    )

    monitor = BuildLogMonitor(tmp_path / "logs")
    session = monitor.create_session(
        "Duplicate", source_id="oscam-main"
    )
    manager = workspace_manager.BuildWorkspaceManager(monitor)

    manager.prepare(session["build_id"])

    with pytest.raises(ValueError, match="already assigned"):
        manager.prepare(session["build_id"])


def test_legacy_session_without_workspace_path_loads(tmp_path):
    import json

    monitor = BuildLogMonitor(tmp_path / "logs")
    session = monitor.create_session("Legacy")

    metadata = (
        tmp_path / "logs" / "builds" / session["build_id"] / "build.json"
    )
    data = json.loads(metadata.read_text(encoding="utf-8"))
    data.pop("workspace_path")
    metadata.write_text(json.dumps(data), encoding="utf-8")

    restored = BuildLogMonitor(tmp_path / "logs")
    assert (
        restored.get_session(session["build_id"])["workspace_path"] is None
    )



def test_concurrent_workspace_preparation(tmp_path, monkeypatch):
    """Only one preparation may publish a workspace for a build ID."""
    import threading

    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:")
    (source / "oscam.c").write_text("original")

    root = tmp_path / "workspaces"
    monkeypatch.setattr(workspace_manager.config, "WORKSPACE_DIR", root)
    monkeypatch.setattr(
        workspace_manager,
        "resolve_build_source",
        lambda source_id: source,
    )

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Concurrent Workspace", source_id="oscam-main"
    )["build_id"]
    manager = workspace_manager.BuildWorkspaceManager(monitor)

    barrier = threading.Barrier(3)
    results = []
    errors = []

    def execute():
        try:
            barrier.wait(timeout=5)
            results.append(manager.prepare(build_id))
        except Exception as exc:
            errors.append(exc)

    workers = [
        threading.Thread(target=execute, daemon=True)
        for _ in range(2)
    ]

    for worker in workers:
        worker.start()

    barrier.wait(timeout=5)

    for worker in workers:
        worker.join(timeout=5)

    assert all(not worker.is_alive() for worker in workers)
    assert len(results) == 1
    assert len(errors) == 1
    assert results[0]["workspace_path"] == str(root / build_id)
    assert (root / build_id / "oscam.c").read_text() == "original"
    assert not list(root.glob(f".{build_id}.*.tmp"))

    restored = BuildLogMonitor(tmp_path / "logs")
    assert restored.get_session(build_id)["workspace_path"] == str(
        root / build_id
    )



def test_validate_workspace_accepts_assigned_path(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:")

    root = tmp_path / "workspaces"
    monkeypatch.setattr(workspace_manager.config, "WORKSPACE_DIR", root)
    monkeypatch.setattr(
        workspace_manager,
        "resolve_build_source",
        lambda source_id: source,
    )

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Valid Workspace", source_id="oscam-main"
    )["build_id"]

    manager = workspace_manager.BuildWorkspaceManager(monitor)
    manager.prepare(build_id)

    assert manager.validate_workspace(build_id) == root / build_id


def test_validate_workspace_rejects_tampered_path(tmp_path, monkeypatch):
    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(workspace_manager.config, "WORKSPACE_DIR", root)

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Tampered Workspace", source_id="oscam-main"
    )["build_id"]

    outside = tmp_path / "outside"
    outside.mkdir()
    monitor.assign_workspace(build_id, str(outside))

    manager = workspace_manager.BuildWorkspaceManager(monitor)

    with pytest.raises(ValueError, match="does not match"):
        manager.validate_workspace(build_id)


def test_validate_workspace_rejects_symlink(tmp_path, monkeypatch):
    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(workspace_manager.config, "WORKSPACE_DIR", root)

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Symlink Workspace", source_id="oscam-main"
    )["build_id"]

    outside = tmp_path / "outside"
    outside.mkdir()
    (root / build_id).symlink_to(outside, target_is_directory=True)
    monitor.assign_workspace(build_id, str(root / build_id))

    manager = workspace_manager.BuildWorkspaceManager(monitor)

    with pytest.raises(ValueError, match="symlink"):
        manager.validate_workspace(build_id)


def test_validate_workspace_rejects_unassigned_session(tmp_path):
    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Unassigned", source_id="oscam-main"
    )["build_id"]

    manager = workspace_manager.BuildWorkspaceManager(monitor)

    with pytest.raises(ValueError, match="no assigned workspace"):
        manager.validate_workspace(build_id)



def test_open_workspace_returns_directory_fd(tmp_path, monkeypatch):
    import os

    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(workspace_manager.config, "WORKSPACE_DIR", root)

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Open Workspace", source_id="oscam-main"
    )["build_id"]

    workspace = root / build_id
    workspace.mkdir()
    monitor.assign_workspace(build_id, str(workspace))

    manager = workspace_manager.BuildWorkspaceManager(monitor)

    with manager.open_workspace(build_id) as fd:
        assert os.fstat(fd).st_ino == workspace.stat().st_ino
        assert os.fstat(fd).st_dev == workspace.stat().st_dev


def test_open_workspace_rejects_replaced_symlink(tmp_path, monkeypatch):
    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(workspace_manager.config, "WORKSPACE_DIR", root)

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Replaced Workspace", source_id="oscam-main"
    )["build_id"]

    workspace = root / build_id
    workspace.mkdir()
    monitor.assign_workspace(build_id, str(workspace))

    outside = tmp_path / "outside"
    outside.mkdir()

    workspace.rmdir()
    workspace.symlink_to(outside, target_is_directory=True)

    manager = workspace_manager.BuildWorkspaceManager(monitor)

    with pytest.raises(OSError):
        with manager.open_workspace(build_id):
            pass


def test_open_workspace_rejects_wrong_session_path(tmp_path, monkeypatch):
    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(workspace_manager.config, "WORKSPACE_DIR", root)

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Wrong Path", source_id="oscam-main"
    )["build_id"]

    outside = tmp_path / "outside"
    outside.mkdir()
    monitor.assign_workspace(build_id, str(outside))

    manager = workspace_manager.BuildWorkspaceManager(monitor)

    with pytest.raises(ValueError, match="does not match"):
        with manager.open_workspace(build_id):
            pass



def test_open_workspace_rejects_parent_symlink(tmp_path, monkeypatch):
    real_parent = tmp_path / "real"
    real_parent.mkdir()

    linked_parent = tmp_path / "linked"
    linked_parent.symlink_to(real_parent, target_is_directory=True)

    root = linked_parent / "workspaces"
    root.mkdir()

    monkeypatch.setattr(workspace_manager.config, "WORKSPACE_DIR", root)

    monitor = BuildLogMonitor(tmp_path / "logs")
    build_id = monitor.create_session(
        "Parent Symlink", source_id="oscam-main"
    )["build_id"]

    workspace = root / build_id
    workspace.mkdir()
    monitor.assign_workspace(build_id, str(workspace))

    manager = workspace_manager.BuildWorkspaceManager(monitor)

    with pytest.raises(OSError):
        with manager.open_workspace(build_id):
            pass


@pytest.fixture(autouse=True)
def isolated_checkout_lock(tmp_path, monkeypatch):
    from app.services.source_manager import locking

    monkeypatch.setattr(
        locking,
        "SOURCE_DIR",
        tmp_path / "managed-sources",
    )
