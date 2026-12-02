"""Tests for workspace locking and atomic exchange."""

import ctypes
import errno
import os
from unittest.mock import Mock

import pytest

from app.services.patch_manager import (
    workspace_exchange as exchange,
)

from app.services.patch_manager.workspace_lock import (
    WorkspaceBusyError,
    lock_workspace,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
)


@pytest.fixture
def workspaces(tmp_path):
    original = tmp_path / "original"
    staged = tmp_path / "staged"

    original.mkdir()
    staged.mkdir()

    (original / "oscam.c").write_bytes(
        b"original"
    )

    (staged / "oscam.c").write_bytes(
        b"patched"
    )

    return original, staged


@pytest.fixture(autouse=True)
def prevent_real_exchange(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real exchange forbidden.")

    monkeypatch.setattr(
        exchange, "_rename_exchange", forbidden
    )


def test_workspace_lock(workspaces):
    original, staged = workspaces

    with lock_workspace(original) as locked:
        assert locked == original


def test_duplicate_lock_rejected(workspaces):
    original, staged = workspaces

    with lock_workspace(original):
        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(original):
                pytest.fail("Duplicate lock accepted.")


def test_independent_workspace_locks(workspaces):
    original, staged = workspaces

    with lock_workspace(original):
        with lock_workspace(staged):
            assert original != staged


def test_lock_released_after_success(workspaces):
    original, staged = workspaces

    with lock_workspace(original):
        pass

    with lock_workspace(original):
        pass


def test_lock_released_after_failure(workspaces):
    original, staged = workspaces

    with pytest.raises(RuntimeError):
        with lock_workspace(original):
            raise RuntimeError(
                "Simulated transaction failure"
            )

    with lock_workspace(original):
        pass


def test_lock_file_permissions(workspaces):
    original, staged = workspaces

    with lock_workspace(original):
        files = list(
            original.parent.glob(
                ".workspace-*.lock"
            )
        )

        assert len(files) == 1

        assert (
            files[0].stat().st_mode & 0o777
        ) == 0o600


def test_unsafe_lock_permissions(workspaces):
    original, staged = workspaces

    with lock_workspace(original):
        pass

    lock = next(
        original.parent.glob(
            ".workspace-*.lock"
        )
    )

    lock.chmod(0o666)

    with pytest.raises(PatchTransactionError):
        with lock_workspace(original):
            pytest.fail("Unsafe lock accepted.")


def test_lock_symlink_rejected(workspaces):
    original, staged = workspaces

    with lock_workspace(original):
        pass

    lock = next(
        original.parent.glob(
            ".workspace-*.lock"
        )
    )

    lock.unlink()
    lock.symlink_to(original / "oscam.c")

    with pytest.raises(OSError):
        with lock_workspace(original):
            pytest.fail("Symlink lock accepted.")

    assert (
        original / "oscam.c"
    ).read_bytes() == b"original"


def test_lock_hardlink_rejected(workspaces):
    original, staged = workspaces

    with lock_workspace(original):
        pass

    lock = next(
        original.parent.glob(
            ".workspace-*.lock"
        )
    )

    os.link(
        lock, original.parent / "second-lock"
    )

    with pytest.raises(PatchTransactionError):
        with lock_workspace(original):
            pytest.fail("Hardlink lock accepted.")


def test_exchange_arguments(workspaces, monkeypatch):
    original, staged = workspaces
    calls = []

    def simulated(
        first_fd,
        first_name,
        second_fd,
        second_name,
    ):
        assert os.fstat(first_fd)
        assert os.fstat(second_fd)

        calls.append(
            (first_name, second_name)
        )

    monkeypatch.setattr(
        exchange,
        "_rename_exchange",
        simulated,
    )

    exchange.exchange_workspaces(
        original, staged
    )

    assert calls == [
        (b"original", b"staged")
    ]


def test_exchange_failure_preserves_original(
    workspaces, monkeypatch
):
    original, staged = workspaces

    def fail(*args):
        raise exchange.WorkspaceExchangeError(
            "Simulated exchange failure"
        )

    monkeypatch.setattr(
        exchange, "_rename_exchange", fail
    )

    with pytest.raises(
        exchange.WorkspaceExchangeError
    ):
        exchange.exchange_workspaces(
            original, staged
        )

    assert (
        original / "oscam.c"
    ).read_bytes() == b"original"

    assert (
        staged / "oscam.c"
    ).read_bytes() == b"patched"


def test_identical_workspace_rejected(workspaces):
    original, staged = workspaces

    with pytest.raises(
        exchange.WorkspaceExchangeError
    ):
        exchange.exchange_workspaces(
            original, original
        )


@pytest.mark.parametrize("reverse", [False, True])
def test_nested_workspace_rejected(
    workspaces, reverse
):
    original, staged = workspaces

    nested = original / "nested"
    nested.mkdir()

    first, second = (
        (nested, original)
        if reverse
        else (original, nested)
    )

    with pytest.raises(
        exchange.WorkspaceExchangeError
    ):
        exchange.exchange_workspaces(
            first, second
        )


def test_missing_workspace_rejected(workspaces):
    original, staged = workspaces

    with pytest.raises(PatchTransactionError):
        exchange.exchange_workspaces(
            original,
            staged / "missing",
        )


def test_symlink_workspace_rejected(workspaces):
    original, staged = workspaces

    link = original.parent / "link"
    link.symlink_to(
        staged, target_is_directory=True
    )

    with pytest.raises(PatchTransactionError):
        exchange.exchange_workspaces(
            original, link
        )


def test_exchange_descriptors_closed(
    workspaces, monkeypatch
):
    original, staged = workspaces
    descriptors = []

    def simulated(first_fd, a, second_fd, b):
        descriptors.extend(
            [first_fd, second_fd]
        )

    monkeypatch.setattr(
        exchange,
        "_rename_exchange",
        simulated,
    )

    exchange.exchange_workspaces(
        original, staged
    )

    for fd in descriptors:
        with pytest.raises(OSError):
            os.fstat(fd)
