"""Tests for nested workspace operation locking."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.patch_manager.workspace_scope import (
    workspace_operation_scope,
)
from app.services.patch_manager.workspace_lock import (
    lock_workspace,
    WorkspaceBusyError,
)
from app.services.patch_manager.transaction import (
    PatchTransactionError,
)


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    return root


def test_scope_acquires_original_lock(workspace):
    with workspace_operation_scope(workspace):
        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(workspace):
                pytest.fail("Unexpected lock acquisition")


def test_nested_scope_same_thread(workspace):
    with workspace_operation_scope(workspace) as outer:
        with workspace_operation_scope(workspace) as inner:
            assert outer == inner == workspace


def test_three_nested_scopes(workspace):
    with workspace_operation_scope(workspace):
        with workspace_operation_scope(workspace):
            with workspace_operation_scope(workspace):
                pass


def test_inner_exit_does_not_release_lock(workspace):
    with workspace_operation_scope(workspace):
        with workspace_operation_scope(workspace):
            pass

        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(workspace):
                pass


def test_outer_exit_releases_lock(workspace):
    with workspace_operation_scope(workspace):
        pass

    with lock_workspace(workspace):
        pass


def test_exception_releases_lock(workspace):
    with pytest.raises(RuntimeError):
        with workspace_operation_scope(workspace):
            raise RuntimeError("Simulated failure")

    with lock_workspace(workspace):
        pass


def test_nested_exception_preserves_outer_lock(workspace):
    with workspace_operation_scope(workspace):
        with pytest.raises(RuntimeError):
            with workspace_operation_scope(workspace):
                raise RuntimeError("Nested failure")

        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(workspace):
                pass


def test_other_thread_is_blocked(workspace):
    def attempt():
        with pytest.raises(WorkspaceBusyError):
            with workspace_operation_scope(workspace):
                pytest.fail("Concurrent lock acquired")

    with workspace_operation_scope(workspace):
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(attempt).result(timeout=5)


def test_other_workspace_is_independent(workspace):
    other = workspace.parent / "other"
    other.mkdir()

    with workspace_operation_scope(workspace):
        with workspace_operation_scope(other):
            pass


def test_changed_workspace_identity_is_rejected(workspace):
    with workspace_operation_scope(workspace):
        workspace.rename(workspace.parent / "old")
        workspace.mkdir()

        with pytest.raises(
            PatchTransactionError,
            match="identity changed",
        ):
            with workspace_operation_scope(workspace):
                pass


def test_symlink_workspace_is_rejected(workspace):
    alias = workspace.parent / "alias"
    alias.symlink_to(workspace, target_is_directory=True)

    with pytest.raises(PatchTransactionError):
        with workspace_operation_scope(alias):
            pass


def test_missing_workspace_is_rejected(workspace):
    missing = workspace.parent / "missing"

    with pytest.raises(PatchTransactionError):
        with workspace_operation_scope(missing):
            pass
