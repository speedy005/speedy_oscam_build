"""Offline tests for workspace integrity checks."""

import hashlib
import os
import subprocess

import pytest

from app.services.patch_manager.integrity import (
    WorkspaceIntegrityError,
    snapshot_workspace,
    compare_snapshots,
    assert_workspace_unchanged,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
)

from app.services.patch_manager.application import (
    PatchProcessResult,
    apply_patch_sequence,
)

from app.services.patch_manager.service import (
    discover_patches,
)


@pytest.fixture(autouse=True)
def prevent_real_processes(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real process execution forbidden.")

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()

    (root / "oscam.c").write_bytes(
        b"original\n"
    )

    (root / "module").mkdir()

    (root / "module" / "test.c").write_bytes(
        b"module\n"
    )

    return root


def test_snapshot_counts(workspace):
    snapshot = snapshot_workspace(workspace)

    assert snapshot.file_count == 2
    assert snapshot.directory_count == 2


def test_snapshot_sha256(workspace):
    snapshot = snapshot_workspace(workspace)

    entry = next(
        entry for entry in snapshot.entries
        if entry.path == "oscam.c"
    )

    assert entry.sha256 == hashlib.sha256(
        b"original\n"
    ).hexdigest()

    assert entry.size == 9


def test_identical_snapshots(workspace):
    first = snapshot_workspace(workspace)
    second = snapshot_workspace(workspace)

    assert first == second

    assert_workspace_unchanged(
        first, second
    )


def test_modified_file(workspace):
    before = snapshot_workspace(workspace)

    (workspace / "oscam.c").write_bytes(
        b"modified\n"
    )

    after = snapshot_workspace(workspace)

    assert compare_snapshots(
        before, after
    )["modified"] == ["oscam.c"]


def test_same_size_content_change(workspace):
    before = snapshot_workspace(workspace)

    (workspace / "oscam.c").write_bytes(
        b"changed!\n"
    )

    after = snapshot_workspace(workspace)

    with pytest.raises(WorkspaceIntegrityError):
        assert_workspace_unchanged(
            before, after
        )


def test_added_file(workspace):
    before = snapshot_workspace(workspace)

    (workspace / "new.c").write_bytes(
        b"new"
    )

    after = snapshot_workspace(workspace)

    assert compare_snapshots(
        before, after
    )["added"] == ["new.c"]


def test_removed_file(workspace):
    before = snapshot_workspace(workspace)

    (workspace / "oscam.c").unlink()

    after = snapshot_workspace(workspace)

    assert compare_snapshots(
        before, after
    )["removed"] == ["oscam.c"]


def test_renamed_file(workspace):
    before = snapshot_workspace(workspace)

    (workspace / "oscam.c").rename(
        workspace / "renamed.c"
    )

    after = snapshot_workspace(workspace)

    changes = compare_snapshots(
        before, after
    )

    assert changes["added"] == ["renamed.c"]
    assert changes["removed"] == ["oscam.c"]


def test_added_empty_directory(workspace):
    before = snapshot_workspace(workspace)

    (workspace / "empty").mkdir()

    after = snapshot_workspace(workspace)

    assert compare_snapshots(
        before, after
    )["added"] == ["empty"]


def test_removed_empty_directory(workspace):
    empty = workspace / "empty"
    empty.mkdir()

    before = snapshot_workspace(workspace)

    empty.rmdir()

    after = snapshot_workspace(workspace)

    assert compare_snapshots(
        before, after
    )["removed"] == ["empty"]


def test_file_permission_change(workspace):
    target = workspace / "oscam.c"
    target.chmod(0o600)

    before = snapshot_workspace(workspace)

    target.chmod(0o700)

    after = snapshot_workspace(workspace)

    assert compare_snapshots(
        before, after
    )["modified"] == ["oscam.c"]


def test_directory_permission_change(workspace):
    target = workspace / "module"
    target.chmod(0o700)

    before = snapshot_workspace(workspace)

    target.chmod(0o755)

    after = snapshot_workspace(workspace)

    assert compare_snapshots(
        before, after
    )["modified"] == ["module"]


def test_symlink_rejected(workspace):
    (workspace / "link").symlink_to(
        workspace / "oscam.c"
    )

    with pytest.raises(PatchTransactionError):
        snapshot_workspace(workspace)


def test_hardlink_rejected(workspace):
    os.link(
        workspace / "oscam.c",
        workspace / "hardlink",
    )

    with pytest.raises(PatchTransactionError):
        snapshot_workspace(workspace)


def test_fifo_rejected(workspace):
    os.mkfifo(workspace / "pipe")

    with pytest.raises(PatchTransactionError):
        snapshot_workspace(workspace)


@pytest.mark.parametrize("name", [
    ".git", ".svn", ".hg",
])
def test_repository_metadata_rejected(
    workspace, name
):
    (workspace / name).mkdir()

    with pytest.raises(PatchTransactionError):
        snapshot_workspace(workspace)


@pytest.mark.parametrize("change", [
    "modify",
    "create",
    "delete",
    "rename",
    "chmod",
    "mkdir",
])
def test_dry_run_changes_trigger_rollback(
    workspace, change
):
    patch_dir = workspace.parent / "patches"
    patch_dir.mkdir()

    (patch_dir / "test.patch").write_bytes(
        b"--- a/oscam.c\n"
        b"+++ b/oscam.c\n"
        b"@@ -1 +1 @@\n"
        b"-original\n"
        b"+patched\n"
    )

    patches = discover_patches(patch_dir)

    calls = []

    def runner(plan, dry_run, timeout):
        calls.append(dry_run)

        assert dry_run

        target = plan.workspace / "oscam.c"

        if change == "modify":
            target.write_bytes(b"modified\n")

        elif change == "create":
            (plan.workspace / "new.c").touch()

        elif change == "delete":
            target.unlink()

        elif change == "rename":
            target.rename(
                plan.workspace / "renamed.c"
            )

        elif change == "chmod":
            target.chmod(0o700)

        elif change == "mkdir":
            (plan.workspace / "new-dir").mkdir()

        return PatchProcessResult(
            returncode=0
        )

    report = apply_patch_sequence(
        workspace,
        patches,
        runner=runner,
    )

    assert not report.successful
    assert report.rolled_back
    assert not report.published
    assert report.failed == 1

    assert report.entries[0].phase == "check"

    assert "Dry-run modified workspace" in (
        report.entries[0].error
    )

    assert calls == [True]

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"original\n"
