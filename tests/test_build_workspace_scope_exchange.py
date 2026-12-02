"""Tests for controlled exchange under a workspace scope."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.patch_manager.workspace_scope import (
    workspace_operation_scope,
    exchange_scoped_workspace,
)
from app.services.patch_manager.workspace_lock import (
    lock_workspace,
    WorkspaceBusyError,
)
from app.services.patch_manager.transaction import (
    PatchTransactionError,
)
from app.services.patch_manager import workspace_exchange


@pytest.fixture
def directories(tmp_path):
    root = tmp_path / "workspace"
    staged = tmp_path / "staged"

    root.mkdir()
    staged.mkdir()

    (root / "config.h").write_text("original")
    (staged / "config.h").write_text("candidate")

    return root, staged


def test_exchange_requires_owned_scope(directories):
    root, staged = directories

    with pytest.raises(
        PatchTransactionError, match="owned operation scope"
    ):
        exchange_scoped_workspace(root, staged)

    assert (root / "config.h").read_text() == "original"
    assert (staged / "config.h").read_text() == "candidate"


def test_authorized_exchange_updates_identity(directories):
    root, staged = directories

    with workspace_operation_scope(root):
        exchange_scoped_workspace(root, staged)

        assert (root / "config.h").read_text() == "candidate"
        assert (staged / "config.h").read_text() == "original"

        with workspace_operation_scope(root):
            pass


def test_exchange_preserves_exclusive_lock(directories):
    root, staged = directories

    with workspace_operation_scope(root):
        exchange_scoped_workspace(root, staged)

        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(root):
                pytest.fail("Unexpected lock acquisition")

    with lock_workspace(root):
        pass


def test_exchange_blocks_other_thread(directories):
    root, staged = directories

    def attempt():
        with pytest.raises(WorkspaceBusyError):
            with workspace_operation_scope(root):
                pytest.fail("Unexpected concurrent access")

    with workspace_operation_scope(root):
        exchange_scoped_workspace(root, staged)

        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(attempt).result(timeout=5)


def test_exchange_rejects_same_directory(directories):
    root, _ = directories

    with workspace_operation_scope(root):
        with pytest.raises(PatchTransactionError):
            exchange_scoped_workspace(root, root)


def test_exchange_rejects_other_parent(directories):
    root, staged = directories

    nested = staged / "nested"
    nested.mkdir()

    with workspace_operation_scope(root):
        with pytest.raises(PatchTransactionError):
            exchange_scoped_workspace(root, nested)


def test_exchange_rejects_unexpected_identity(directories):
    root, staged = directories

    with workspace_operation_scope(root):
        root.rename(root.parent / "old")
        root.mkdir()

        with pytest.raises(
            PatchTransactionError, match="identity changed"
        ):
            exchange_scoped_workspace(root, staged)


def test_exchange_rejects_active_candidate(directories):
    root, staged = directories

    with workspace_operation_scope(root):
        with workspace_operation_scope(staged):
            with pytest.raises(
                PatchTransactionError, match="active operation"
            ):
                exchange_scoped_workspace(root, staged)


def test_unverified_exchange_is_rejected(
    directories, monkeypatch
):
    root, staged = directories

    monkeypatch.setattr(
        workspace_exchange,
        "exchange_workspaces",
        lambda *args: None,
    )

    with workspace_operation_scope(root):
        with pytest.raises(
            PatchTransactionError,
            match="identity verification failed",
        ):
            exchange_scoped_workspace(root, staged)

        assert (root / "config.h").read_text() == "original"
        assert (staged / "config.h").read_text() == "candidate"



def test_locked_staging_blocks_exchange(directories):
    root, staged = directories

    with workspace_operation_scope(root):
        with lock_workspace(staged):
            with pytest.raises(WorkspaceBusyError):
                exchange_scoped_workspace(root, staged)

        assert (root / "config.h").read_text() == "original"
        assert (staged / "config.h").read_text() == "candidate"

        with workspace_operation_scope(root):
            pass


def test_both_locks_held_during_exchange(
    directories, monkeypatch
):
    root, staged = directories

    original_exchange = workspace_exchange.exchange_workspaces
    checked = []

    def verify_locks(original, candidate):
        for directory in (original, candidate):
            with pytest.raises(WorkspaceBusyError):
                with lock_workspace(directory):
                    pytest.fail("Unexpected lock acquisition")

        checked.append(True)
        return original_exchange(original, candidate)

    monkeypatch.setattr(
        workspace_exchange,
        "exchange_workspaces",
        verify_locks,
    )

    with workspace_operation_scope(root):
        exchange_scoped_workspace(root, staged)

        assert checked == [True]

        with lock_workspace(staged):
            pass

        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(root):
                pass

    assert (root / "config.h").read_text() == "candidate"


def test_exchange_failure_releases_staging_lock(
    directories, monkeypatch
):
    root, staged = directories

    def fail(*args):
        raise OSError("Simulated exchange failure")

    monkeypatch.setattr(
        workspace_exchange,
        "exchange_workspaces",
        fail,
    )

    with workspace_operation_scope(root):
        with pytest.raises(
            OSError, match="Simulated exchange failure"
        ):
            exchange_scoped_workspace(root, staged)

        with lock_workspace(staged):
            pass

        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(root):
                pass

        with workspace_operation_scope(root):
            pass

    assert (root / "config.h").read_text() == "original"
    assert (staged / "config.h").read_text() == "candidate"



def test_managed_staging_exchange(directories):
    from app.services.patch_manager.transaction import (
        stage_patch_workspace,
    )

    root, _ = directories

    with workspace_operation_scope(root):
        with stage_patch_workspace(root) as candidate:
            (candidate / "config.h").write_text("candidate")

            exchange_scoped_workspace(root, candidate)

            assert (root / "config.h").read_text() == "candidate"
            assert (candidate / "config.h").read_text() == "original"

            with workspace_operation_scope(root):
                pass

            with pytest.raises(WorkspaceBusyError):
                with lock_workspace(root):
                    pytest.fail("Unexpected lock acquisition")


def test_unmanaged_nested_staging_rejected(directories):
    root, staged = directories

    container = root.parent / "unmanaged-staging"
    container.mkdir()

    candidate = container / "workspace"
    staged.rename(candidate)

    with workspace_operation_scope(root):
        with pytest.raises(
            PatchTransactionError,
            match="Invalid workspace exchange layout",
        ):
            exchange_scoped_workspace(root, candidate)

        assert (root / "config.h").read_text() == "original"
        assert (candidate / "config.h").read_text() == "candidate"
