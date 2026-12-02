"""Offline tests for isolated patch transactions."""

import os
import stat

import pytest

from app.services.patch_manager.transaction import (
    PatchTransactionError,
    stage_patch_workspace,
    validate_staged_workspace,
)


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "original"
    root.mkdir()

    (root / "oscam.c").write_bytes(
        b"original source"
    )

    (root / "module").mkdir()

    (root / "module" / "test.c").write_bytes(
        b"original module"
    )

    return root


def test_workspace_copy(workspace):
    with stage_patch_workspace(workspace) as staged:
        assert staged != workspace

        assert (
            staged / "oscam.c"
        ).read_bytes() == b"original source"

        assert (
            staged / "module" / "test.c"
        ).read_bytes() == b"original module"


def test_original_remains_unchanged(workspace):
    with stage_patch_workspace(workspace) as staged:
        (staged / "oscam.c").write_bytes(
            b"patched source"
        )

        assert (
            workspace / "oscam.c"
        ).read_bytes() == b"original source"

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"original source"


def test_staging_cleanup_after_success(workspace):
    with stage_patch_workspace(workspace) as staged:
        temporary = staged.parent
        assert temporary.exists()

    assert not staged.exists()
    assert not temporary.exists()


def test_staging_cleanup_after_failure(workspace):
    with pytest.raises(RuntimeError):
        with stage_patch_workspace(workspace) as staged:
            temporary = staged.parent

            (staged / "oscam.c").write_bytes(
                b"partially patched"
            )

            raise RuntimeError(
                "Simulated patch failure"
            )

    assert not temporary.exists()

    assert (
        workspace / "oscam.c"
    ).read_bytes() == b"original source"


def test_deleted_staged_file_preserves_original(
    workspace
):
    with stage_patch_workspace(workspace) as staged:
        (staged / "oscam.c").unlink()

    assert (workspace / "oscam.c").exists()


def test_created_staged_file_not_in_original(
    workspace
):
    with stage_patch_workspace(workspace) as staged:
        (staged / "new.c").write_bytes(
            b"new source"
        )

    assert not (workspace / "new.c").exists()


def test_executable_permission_preserved(workspace):
    script = workspace / "config.sh"
    script.write_bytes(b"test")
    script.chmod(0o700)

    with stage_patch_workspace(workspace) as staged:
        mode = (staged / "config.sh").stat().st_mode

        assert mode & stat.S_IXUSR


@pytest.mark.parametrize("name", [".git", ".svn"])
def test_repository_metadata_excluded(
    workspace, name
):
    metadata = workspace / name
    metadata.mkdir()

    (metadata / "config").write_bytes(
        b"repository metadata"
    )

    with stage_patch_workspace(workspace) as staged:
        assert not (staged / name).exists()

    assert metadata.exists()


def test_missing_workspace(tmp_path):
    with pytest.raises(PatchTransactionError):
        with stage_patch_workspace(
            tmp_path / "missing"
        ):
            pytest.fail("Unexpected workspace.")


def test_workspace_symlink(workspace):
    link = workspace.parent / "link"
    link.symlink_to(
        workspace, target_is_directory=True
    )

    with pytest.raises(PatchTransactionError):
        with stage_patch_workspace(link):
            pytest.fail("Symlink accepted.")


def test_workspace_parent_symlink(workspace):
    link = workspace.parent / "parent-link"

    link.symlink_to(
        workspace.parent,
        target_is_directory=True,
    )

    with pytest.raises(PatchTransactionError):
        with stage_patch_workspace(
            link / workspace.name
        ):
            pytest.fail("Symlink parent accepted.")


def test_source_symlink_rejected(workspace):
    (workspace / "link.c").symlink_to(
        workspace / "oscam.c"
    )

    with pytest.raises(PatchTransactionError):
        with stage_patch_workspace(workspace):
            pytest.fail("Source symlink accepted.")


def test_source_fifo_rejected(workspace):
    os.mkfifo(workspace / "pipe")

    with pytest.raises(PatchTransactionError):
        with stage_patch_workspace(workspace):
            pytest.fail("Special file accepted.")


def test_staged_symlink_rejected(workspace):
    with stage_patch_workspace(workspace) as staged:
        (staged / "link.c").symlink_to(
            workspace / "oscam.c"
        )

        with pytest.raises(PatchTransactionError):
            validate_staged_workspace(staged)


def test_staged_hardlink_rejected(workspace):
    with stage_patch_workspace(workspace) as staged:
        os.link(
            workspace / "oscam.c",
            staged / "hardlink.c",
        )

        with pytest.raises(PatchTransactionError):
            validate_staged_workspace(staged)


@pytest.mark.parametrize("name", [
    ".git", ".svn", ".hg", ".GIT",
])
def test_staged_repository_metadata_rejected(
    workspace, name
):
    with stage_patch_workspace(workspace) as staged:
        (staged / name).mkdir()

        with pytest.raises(PatchTransactionError):
            validate_staged_workspace(staged)


def test_staged_special_file_rejected(workspace):
    with stage_patch_workspace(workspace) as staged:
        os.mkfifo(staged / "pipe")

        with pytest.raises(PatchTransactionError):
            validate_staged_workspace(staged)


def test_staged_setuid_file_rejected(workspace):
    with stage_patch_workspace(workspace) as staged:
        (staged / "oscam.c").chmod(0o4700)

        with pytest.raises(PatchTransactionError):
            validate_staged_workspace(staged)


def test_independent_transactions(workspace):
    with stage_patch_workspace(workspace) as first:
        with stage_patch_workspace(workspace) as second:
            assert first != second

            (first / "oscam.c").write_bytes(
                b"first transaction"
            )

            assert (
                second / "oscam.c"
            ).read_bytes() == b"original source"


def test_valid_staged_workspace(workspace):
    with stage_patch_workspace(workspace) as staged:
        validate_staged_workspace(staged)
