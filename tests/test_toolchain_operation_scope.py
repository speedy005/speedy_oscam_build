import os

import pytest

from app.services.toolchain_manager.operation_scope import (
    ToolchainOperationError,
    toolchain_operation,
    operation_active,
)

from app.services.toolchain_manager.process_lock import (
    LOCK_FILENAME,
    ToolchainBusyError,
    toolchain_process_lock,
)


def test_operation_active(tmp_path):
    assert not operation_active(tmp_path)

    with toolchain_operation(tmp_path):
        assert operation_active(tmp_path)

    assert not operation_active(tmp_path)


def test_process_lock_acquired(tmp_path):
    with toolchain_operation(tmp_path):
        assert (tmp_path / LOCK_FILENAME).is_file()

        with pytest.raises(ToolchainBusyError):
            with toolchain_process_lock(tmp_path):
                pytest.fail("Lock unexpectedly acquired.")


def test_nested_operation(tmp_path):
    with toolchain_operation(tmp_path):
        with toolchain_operation(tmp_path):
            assert operation_active(tmp_path)

        assert operation_active(tmp_path)

    assert not operation_active(tmp_path)


def test_multiple_nested_operations(tmp_path):
    with toolchain_operation(tmp_path):
        with toolchain_operation(tmp_path):
            with toolchain_operation(tmp_path):
                assert operation_active(tmp_path)

    assert not operation_active(tmp_path)


def test_nested_different_root(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"

    first.mkdir()
    second.mkdir()

    with toolchain_operation(first):
        with pytest.raises(ToolchainOperationError):
            with toolchain_operation(second):
                pytest.fail("Different root accepted.")

        assert operation_active(first)


def test_nested_exception(tmp_path):
    with toolchain_operation(tmp_path):
        with pytest.raises(RuntimeError, match="Failure"):
            with toolchain_operation(tmp_path):
                raise RuntimeError("Failure")

        assert operation_active(tmp_path)

    assert not operation_active(tmp_path)


def test_outer_exception(tmp_path):
    with pytest.raises(RuntimeError, match="Failure"):
        with toolchain_operation(tmp_path):
            raise RuntimeError("Failure")

    assert not operation_active(tmp_path)

    with toolchain_operation(tmp_path):
        assert operation_active(tmp_path)


def test_external_lock_rejected(tmp_path):
    with toolchain_process_lock(tmp_path):
        with pytest.raises(ToolchainBusyError):
            with toolchain_operation(tmp_path):
                pytest.fail("External lock ignored.")

    assert not operation_active(tmp_path)


def test_missing_root(tmp_path):
    root = tmp_path / "missing"

    with pytest.raises(FileNotFoundError):
        with toolchain_operation(root):
            pass

    assert not root.exists()


def test_create_root(tmp_path):
    root = tmp_path / "new"

    with toolchain_operation(root, create_root=True):
        assert root.is_dir()
        assert operation_active(root)


def test_symlink_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()

    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)

    with pytest.raises(OSError):
        with toolchain_operation(link):
            pass


@pytest.mark.parametrize("value", [
    None,
    1,
    "yes",
])
def test_invalid_create_option(tmp_path, value):
    with pytest.raises(ValueError):
        with toolchain_operation(
            tmp_path, create_root=value
        ):
            pass


def test_relative_and_absolute_root(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)

    with toolchain_operation("."):
        with toolchain_operation(tmp_path):
            assert operation_active(tmp_path)


def test_replaced_root_detected(tmp_path):
    root = tmp_path / "root"
    root.mkdir()

    with toolchain_operation(root):
        root.rename(tmp_path / "previous")
        root.mkdir()

        with pytest.raises(ToolchainOperationError):
            with toolchain_operation(root):
                pytest.fail("Replaced root accepted.")


def test_other_root_not_active(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"

    first.mkdir()
    second.mkdir()

    with toolchain_operation(first):
        assert not operation_active(second)


def test_operation_reusable(tmp_path):
    for _ in range(3):
        with toolchain_operation(tmp_path):
            assert operation_active(tmp_path)

        assert not operation_active(tmp_path)
