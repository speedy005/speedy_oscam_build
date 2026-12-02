"""Offline tests for shared toolchain access."""

import pytest

from app.services.toolchain_manager.process_lock import (
    toolchain_process_lock,
    ToolchainBusyError,
    LOCK_FILENAME,
)


def test_multiple_readers(tmp_path):
    with toolchain_process_lock(tmp_path, shared=True):
        with toolchain_process_lock(tmp_path, shared=True):
            assert (tmp_path / LOCK_FILENAME).is_file()


def test_reader_blocks_writer(tmp_path):
    with toolchain_process_lock(tmp_path, shared=True):
        with pytest.raises(ToolchainBusyError):
            with toolchain_process_lock(tmp_path):
                pytest.fail("Writer unexpectedly acquired lock")


def test_writer_blocks_reader(tmp_path):
    with toolchain_process_lock(tmp_path):
        with pytest.raises(ToolchainBusyError):
            with toolchain_process_lock(tmp_path, shared=True):
                pytest.fail("Reader unexpectedly acquired lock")


def test_writer_blocks_writer(tmp_path):
    with toolchain_process_lock(tmp_path):
        with pytest.raises(ToolchainBusyError):
            with toolchain_process_lock(tmp_path):
                pytest.fail("Second writer acquired lock")


def test_writer_after_reader(tmp_path):
    with toolchain_process_lock(tmp_path, shared=True):
        pass

    with toolchain_process_lock(tmp_path):
        pass


def test_reader_after_writer(tmp_path):
    with toolchain_process_lock(tmp_path):
        pass

    with toolchain_process_lock(tmp_path, shared=True):
        pass


def test_reader_releases_lock_after_exception(tmp_path):
    with pytest.raises(RuntimeError):
        with toolchain_process_lock(tmp_path, shared=True):
            raise RuntimeError("Simulated build failure")

    with toolchain_process_lock(tmp_path):
        pass


def test_lock_file_preserved(tmp_path):
    with toolchain_process_lock(tmp_path, shared=True):
        inode = (tmp_path / LOCK_FILENAME).stat().st_ino

    with toolchain_process_lock(tmp_path):
        assert (tmp_path / LOCK_FILENAME).stat().st_ino == inode


@pytest.mark.parametrize("value", [1, 0, None, "true", "false"])
def test_invalid_shared_option(tmp_path, value):
    with pytest.raises(ValueError):
        with toolchain_process_lock(tmp_path, shared=value):
            pytest.fail("Invalid lock option accepted")

    assert not (tmp_path / LOCK_FILENAME).exists()


def test_different_roots_independent(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"

    first.mkdir()
    second.mkdir()

    with toolchain_process_lock(first, shared=True):
        with toolchain_process_lock(second):
            pass
