"""Offline tests for source tree fingerprints."""

import os
import shutil

import pytest

from app.services.build_engine import workspace
from app.services.build_engine import source_fingerprint as service

fingerprint = service.fingerprint_source_tree


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "source"
    root.mkdir()

    (root / "oscam.c").write_bytes(b"original")
    (root / "config.h").write_bytes(b"#define WEBIF 1")
    (root / "webif").mkdir()

    return root


def test_deterministic(tree):
    assert fingerprint(tree) == fingerprint(tree)
    assert len(fingerprint(tree)) == 64


def test_identical_copy(tree, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(tree, copy)

    assert fingerprint(tree) == fingerprint(copy)


@pytest.mark.parametrize(
    "operation",
    [
        "content",
        "rename",
        "remove",
        "add",
        "directory",
        "executable",
        "hidden",
    ],
)
def test_changes_detected(tree, operation):
    before = fingerprint(tree)

    if operation == "content":
        (tree / "oscam.c").write_bytes(b"modified")
    elif operation == "rename":
        (tree / "oscam.c").rename(tree / "other.c")
    elif operation == "remove":
        (tree / "oscam.c").unlink()
    elif operation == "add":
        (tree / "extra.c").write_bytes(b"new")
    elif operation == "directory":
        (tree / "empty").mkdir()
    elif operation == "executable":
        file = tree / "oscam.c"
        file.chmod(file.stat().st_mode ^ 0o100)
    elif operation == "hidden":
        (tree / ".ignored-file").write_bytes(b"hidden")

    assert fingerprint(tree) != before


@pytest.mark.parametrize("name", [".git", ".svn"])
def test_repository_metadata_excluded(tree, name):
    before = fingerprint(tree)

    metadata = tree / name
    metadata.mkdir()
    (metadata / "data").write_bytes(b"metadata")

    assert fingerprint(tree) == before


def test_non_executable_permissions_ignored(tree):
    before = fingerprint(tree)

    (tree / "oscam.c").chmod(0o600)

    assert fingerprint(tree) == before


def test_symlink_rejected(tree):
    (tree / "link").symlink_to(tree / "oscam.c")

    with pytest.raises(service.SourceFingerprintError):
        fingerprint(tree)


def test_fifo_rejected(tree):
    os.mkfifo(tree / "pipe")

    with pytest.raises(service.SourceFingerprintError):
        fingerprint(tree)


def test_entry_limit(tree, monkeypatch):
    monkeypatch.setattr(service, "MAX_ENTRIES", 1)

    with pytest.raises(
        service.SourceFingerprintError,
        match="entry limit",
    ):
        fingerprint(tree)


def test_size_limit(tree, monkeypatch):
    monkeypatch.setattr(service, "MAX_BYTES", 1)

    with pytest.raises(
        service.SourceFingerprintError,
        match="size limit",
    ):
        fingerprint(tree)


def test_depth_limit(tree, monkeypatch):
    monkeypatch.setattr(service, "MAX_DEPTH", 0)

    with pytest.raises(
        service.SourceFingerprintError,
        match="depth limit",
    ):
        fingerprint(tree)


def test_verified_workspace(tree, tmp_path):
    root = tmp_path / "workspaces"

    result = workspace.prepare_build_workspace(
        "a" * 32,
        tree,
        workspace_dir=root,
    )

    assert fingerprint(result) == fingerprint(tree)


@pytest.mark.parametrize(
    "changed_tree", ["source", "staging"]
)
def test_modified_tree_not_published(
    tree, tmp_path, monkeypatch, changed_tree
):
    root = tmp_path / "workspaces"

    original = workspace._copy_source_safely

    def changed(source, staging):
        original(source, staging)

        target = (
            source if changed_tree == "source"
            else staging
        )

        (target / "oscam.c").write_bytes(b"changed")

    monkeypatch.setattr(
        workspace, "_copy_source_safely", changed
    )

    with pytest.raises(
        workspace.BuildWorkspaceError,
        match="fingerprint mismatch",
    ):
        workspace.prepare_build_workspace(
            "a" * 32,
            tree,
            workspace_dir=root,
        )

    assert not (root / ("a" * 32)).exists()
    assert list(root.iterdir()) == []
