import errno
import os
import fcntl

import pytest

from app.services.toolchain_manager import process_lock

from app.services.toolchain_manager.process_lock import (
    LOCK_FILENAME,
    ToolchainBusyError,
    ToolchainLockError,
    toolchain_process_lock,
)


def test_lock_acquired(tmp_path):
    with toolchain_process_lock(tmp_path):
        assert (tmp_path / LOCK_FILENAME).is_file()


def test_lock_file_persists(tmp_path):
    with toolchain_process_lock(tmp_path):
        pass

    assert (tmp_path / LOCK_FILENAME).is_file()


def test_second_lock_rejected(tmp_path):
    with toolchain_process_lock(tmp_path):
        with pytest.raises(ToolchainBusyError):
            with toolchain_process_lock(tmp_path):
                pytest.fail("Second lock acquired.")


def test_lock_reusable(tmp_path):
    with toolchain_process_lock(tmp_path):
        pass

    with toolchain_process_lock(tmp_path):
        pass


def test_lock_released_after_exception(tmp_path):
    with pytest.raises(RuntimeError, match="Test failure"):
        with toolchain_process_lock(tmp_path):
            raise RuntimeError("Test failure")

    with toolchain_process_lock(tmp_path):
        pass


def test_independent_roots(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"

    first.mkdir()
    second.mkdir()

    with toolchain_process_lock(first):
        with toolchain_process_lock(second):
            pass


def test_missing_root(tmp_path):
    root = tmp_path / "missing"

    with pytest.raises(FileNotFoundError):
        with toolchain_process_lock(root):
            pass

    assert not root.exists()


def test_symlink_root_rejected(tmp_path):
    root = tmp_path / "root"
    root.mkdir()

    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)

    with pytest.raises(OSError):
        with toolchain_process_lock(link):
            pass


def test_symlink_lock_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("unchanged")

    (tmp_path / LOCK_FILENAME).symlink_to(outside)

    with pytest.raises(OSError):
        with toolchain_process_lock(tmp_path):
            pass

    assert outside.read_text() == "unchanged"


def test_hardlink_lock_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("unchanged")

    os.link(outside, tmp_path / LOCK_FILENAME)

    with pytest.raises(ToolchainLockError):
        with toolchain_process_lock(tmp_path):
            pass

    assert outside.read_text() == "unchanged"


def test_directory_lock_rejected(tmp_path):
    (tmp_path / LOCK_FILENAME).mkdir()

    with pytest.raises(OSError):
        with toolchain_process_lock(tmp_path):
            pass


def test_fifo_lock_rejected(tmp_path):
    os.mkfifo(tmp_path / LOCK_FILENAME)

    with pytest.raises(ToolchainLockError):
        with toolchain_process_lock(tmp_path):
            pass


@pytest.mark.parametrize("error_code", [
    errno.EACCES,
    errno.EAGAIN,
])
def test_busy_error(tmp_path, monkeypatch, error_code):
    def busy(*args, **kwargs):
        raise OSError(error_code, "Busy")

    monkeypatch.setattr(
        process_lock.fcntl,
        "flock",
        busy,
    )

    with pytest.raises(ToolchainBusyError):
        with toolchain_process_lock(tmp_path):
            pass


def test_unexpected_lock_error(tmp_path, monkeypatch):
    def failure(*args, **kwargs):
        raise OSError(errno.EIO, "Lock failure")

    monkeypatch.setattr(
        process_lock.fcntl,
        "flock",
        failure,
    )

    with pytest.raises(OSError, match="Lock failure"):
        with toolchain_process_lock(tmp_path):
            pass


def test_lock_inode_preserved(tmp_path):
    with toolchain_process_lock(tmp_path):
        first = (tmp_path / LOCK_FILENAME).stat().st_ino

    with toolchain_process_lock(tmp_path):
        second = (tmp_path / LOCK_FILENAME).stat().st_ino

    assert first == second


def test_external_file_descriptor_lock(tmp_path):
    path = tmp_path / LOCK_FILENAME

    with path.open("wb") as stream:
        fcntl.flock(
            stream.fileno(),
            fcntl.LOCK_EX | fcntl.LOCK_NB,
        )

        with pytest.raises(ToolchainBusyError):
            with toolchain_process_lock(tmp_path):
                pass

    with toolchain_process_lock(tmp_path):
        pass


def test_replaced_lock_detected(tmp_path, monkeypatch):
    original = process_lock.fcntl.flock

    def replace_lock(fd, operation):
        result = original(fd, operation)

        if operation == (
            fcntl.LOCK_EX | fcntl.LOCK_NB
        ):
            path = tmp_path / LOCK_FILENAME
            path.rename(tmp_path / "previous-lock")
            path.touch()

        return result

    monkeypatch.setattr(
        process_lock.fcntl,
        "flock",
        replace_lock,
    )

    with pytest.raises(
        ToolchainLockError,
        match="lock file changed",
    ):
        with toolchain_process_lock(tmp_path):
            pytest.fail("Changed lock accepted.")
