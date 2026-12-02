"""Offline tests for verified backup identities."""

import pytest

from app.services.patch_manager.backup import (
    BackupIdentity,
    PatchBackupError,
    identify_backup,
    verify_backup,
)

from app.services.patch_manager.marker import (
    AppliedPatch,
    mark_patched,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
)


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()

    (root / "oscam.c").write_bytes(b"original\n")
    (root / "config.h").write_bytes(b"configuration\n")

    return root


def identify(workspace):
    return identify_backup(
        workspace,
        source_id="oscam",
        revision="a" * 40,
    )


def test_backup_identity(workspace):
    identity = identify(workspace)

    assert isinstance(identity, BackupIdentity)
    assert identity.source_id == "oscam"
    assert identity.revision == "a" * 40
    assert len(identity.sha256) == 64


def test_deterministic_identity(workspace):
    assert identify(workspace) == identify(workspace)


def test_verify_unchanged_backup(workspace):
    verify_backup(workspace, identify(workspace))


def test_modified_file(workspace):
    expected = identify(workspace)

    (workspace / "oscam.c").write_bytes(b"modified\n")

    with pytest.raises(PatchBackupError):
        verify_backup(workspace, expected)


def test_added_file(workspace):
    expected = identify(workspace)

    (workspace / "new.c").write_bytes(b"new\n")

    with pytest.raises(PatchBackupError):
        verify_backup(workspace, expected)


def test_removed_file(workspace):
    expected = identify(workspace)

    (workspace / "config.h").unlink()

    with pytest.raises(PatchBackupError):
        verify_backup(workspace, expected)


def test_modified_permissions(workspace):
    expected = identify(workspace)

    target = workspace / "oscam.c"
    target.chmod((target.stat().st_mode & 0o777) ^ 0o100)

    with pytest.raises(PatchBackupError):
        verify_backup(workspace, expected)


def test_added_directory(workspace):
    expected = identify(workspace)

    (workspace / "new-directory").mkdir()

    with pytest.raises(PatchBackupError):
        verify_backup(workspace, expected)


def test_patched_workspace_rejected(workspace):
    mark_patched(
        workspace,
        (AppliedPatch("oscam-emu.patch", "a" * 64),),
    )

    with pytest.raises(PatchBackupError):
        identify(workspace)


def test_corrupt_marker_rejected(workspace):
    (workspace / ".speedy-patched.json").write_bytes(
        b"invalid"
    )

    with pytest.raises(PatchTransactionError):
        identify(workspace)


def test_symlink_rejected(workspace):
    (workspace / "link.c").symlink_to(
        workspace / "oscam.c"
    )

    with pytest.raises(PatchTransactionError):
        identify(workspace)


def test_invalid_expected_identity(workspace):
    with pytest.raises(PatchBackupError):
        verify_backup(workspace, None)


@pytest.mark.parametrize("value", [
    None,
    "",
    " ",
    123,
    "invalid\nvalue",
    "invalid\0value",
    "a" * 257,
])
def test_invalid_source_id(workspace, value):
    with pytest.raises(PatchBackupError):
        identify_backup(
            workspace,
            source_id=value,
            revision="a" * 40,
        )


@pytest.mark.parametrize("value", [
    None,
    "",
    " ",
    123,
    "invalid\nvalue",
    "invalid\0value",
    "a" * 257,
])
def test_invalid_revision(workspace, value):
    with pytest.raises(PatchBackupError):
        identify_backup(
            workspace,
            source_id="oscam",
            revision=value,
        )


def test_original_files_preserved(workspace):
    expected = identify(workspace)

    verify_backup(workspace, expected)

    assert (workspace / "oscam.c").read_bytes() == b"original\n"
    assert (workspace / "config.h").read_bytes() == b"configuration\n"
    assert len(list(workspace.iterdir())) == 2
