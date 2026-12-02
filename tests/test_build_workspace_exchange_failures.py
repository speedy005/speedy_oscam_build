"""Failure classification for scoped workspace exchange."""

import pytest

from app.services.patch_manager import workspace_exchange
from app.services.patch_manager import workspace_scope

from app.services.patch_manager.workspace_scope import (
    workspace_operation_scope,
    exchange_scoped_workspace,
    WorkspaceExchangePublishedError,
    WorkspaceExchangeUncertainError,
)

from app.services.patch_manager.workspace_lock import (
    lock_workspace,
    WorkspaceBusyError,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
    stage_patch_workspace,
)


@pytest.fixture
def directories(tmp_path):
    root = tmp_path / "workspace"
    staged = tmp_path / "staged"

    root.mkdir()
    staged.mkdir()

    (root / "config.h").write_text("original")
    (staged / "config.h").write_text("candidate")

    return root, staged


def test_failure_after_exchange(directories, monkeypatch):
    root, staged = directories
    original = workspace_exchange.exchange_workspaces

    def fail_after(*args):
        original(*args)
        raise OSError("Failure after exchange")

    monkeypatch.setattr(
        workspace_exchange,
        "exchange_workspaces",
        fail_after,
    )

    with workspace_operation_scope(root):
        with pytest.raises(WorkspaceExchangePublishedError):
            exchange_scoped_workspace(root, staged)

        assert (root / "config.h").read_text() == "candidate"
        assert (staged / "config.h").read_text() == "original"

        with workspace_operation_scope(root):
            pass

        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(root):
                pass

        with lock_workspace(staged):
            pass


def test_failure_before_exchange(directories, monkeypatch):
    root, staged = directories

    def fail_before(*args):
        raise OSError("Failure before exchange")

    monkeypatch.setattr(
        workspace_exchange,
        "exchange_workspaces",
        fail_before,
    )

    with workspace_operation_scope(root):
        with pytest.raises(OSError, match="Failure before"):
            exchange_scoped_workspace(root, staged)

        with workspace_operation_scope(root):
            pass

    assert (root / "config.h").read_text() == "original"
    assert (staged / "config.h").read_text() == "candidate"


@pytest.mark.parametrize("raise_error", [False, True])
def test_uncertain_exchange_blocks_scope(
    directories, monkeypatch, raise_error
):
    root, staged = directories

    def corrupt_exchange(*args):
        root.rename(root.parent / "displaced")
        root.mkdir()

        if raise_error:
            raise OSError("Simulated inconsistent exchange")

    monkeypatch.setattr(
        workspace_exchange,
        "exchange_workspaces",
        corrupt_exchange,
    )

    with workspace_operation_scope(root):
        with pytest.raises(WorkspaceExchangeUncertainError):
            exchange_scoped_workspace(root, staged)

        with pytest.raises(WorkspaceExchangeUncertainError):
            with workspace_operation_scope(root):
                pass

        with pytest.raises(WorkspaceExchangeUncertainError):
            exchange_scoped_workspace(root, staged)

        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(root):
                pass


def test_unreadable_identity_blocks_scope(
    directories, monkeypatch
):
    root, staged = directories

    original = workspace_exchange.exchange_workspaces

    def unavailable(*args):
        raise OSError("Identity unavailable")

    def exchange(*args):
        original(*args)

        monkeypatch.setattr(
            workspace_scope,
            "_identity",
            unavailable,
        )

    with workspace_operation_scope(root):
        monkeypatch.setattr(
            workspace_exchange,
            "exchange_workspaces",
            exchange,
        )

        with pytest.raises(WorkspaceExchangeUncertainError):
            exchange_scoped_workspace(root, staged)

        with pytest.raises(WorkspaceExchangeUncertainError):
            with workspace_operation_scope(root):
                pass


def test_managed_staging_failure_after_exchange(
    directories, monkeypatch
):
    root, _ = directories
    original = workspace_exchange.exchange_workspaces

    def fail_after(*args):
        original(*args)
        raise OSError("Failure after managed exchange")

    monkeypatch.setattr(
        workspace_exchange,
        "exchange_workspaces",
        fail_after,
    )

    with workspace_operation_scope(root):
        with stage_patch_workspace(root) as staged:
            container = staged.parent
            (staged / "config.h").write_text("candidate")

            with pytest.raises(WorkspaceExchangePublishedError):
                exchange_scoped_workspace(root, staged)

            with workspace_operation_scope(root):
                pass

        assert not container.exists()
        assert (root / "config.h").read_text() == "candidate"
