"""Offline tests for build and maintenance coordination."""

import pytest

from app.services.toolchain_manager.build_access import (
    toolchain_build_access,
    ToolchainBuildAccessError,
)
from app.services.toolchain_manager.operation_scope import (
    toolchain_operation,
)
from app.services.toolchain_manager.process_lock import (
    ToolchainBusyError,
    toolchain_process_lock,
)


def test_build_access(tmp_path):
    with toolchain_build_access(tmp_path) as root:
        assert root == tmp_path


def test_multiple_builds(tmp_path):
    with toolchain_build_access(tmp_path):
        with toolchain_build_access(tmp_path):
            pass


def test_build_blocks_maintenance(tmp_path):
    with toolchain_build_access(tmp_path):
        with pytest.raises(ToolchainBusyError):
            with toolchain_operation(tmp_path):
                pytest.fail("Maintenance unexpectedly permitted")


def test_maintenance_blocks_build(tmp_path):
    with toolchain_process_lock(tmp_path):
        with pytest.raises(ToolchainBusyError):
            with toolchain_build_access(tmp_path):
                pytest.fail("Build unexpectedly permitted")


def test_nested_maintenance_blocks_build(tmp_path):
    with toolchain_operation(tmp_path):
        with pytest.raises(ToolchainBuildAccessError):
            with toolchain_build_access(tmp_path):
                pytest.fail("Nested build unexpectedly permitted")


def test_build_failure_releases_lock(tmp_path):
    with pytest.raises(RuntimeError, match="Build failed"):
        with toolchain_build_access(tmp_path):
            raise RuntimeError("Build failed")

    with toolchain_operation(tmp_path):
        pass


def test_maintenance_after_build(tmp_path):
    with toolchain_build_access(tmp_path):
        pass

    with toolchain_operation(tmp_path):
        pass


def test_build_after_maintenance(tmp_path):
    with toolchain_operation(tmp_path):
        pass

    with toolchain_build_access(tmp_path):
        pass


def test_missing_root_not_created(tmp_path):
    root = tmp_path / "missing"

    with pytest.raises(OSError):
        with toolchain_build_access(root):
            pytest.fail("Missing root accepted")

    assert not root.exists()


def test_symlink_root_rejected(tmp_path):
    real = tmp_path / "real"
    real.mkdir()

    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)

    with pytest.raises(OSError):
        with toolchain_build_access(link):
            pytest.fail("Symlink root accepted")
