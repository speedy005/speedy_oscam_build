"""Tests for stable workspace preparation locking."""

import os
import subprocess
import sys

import pytest

from app.services.patch_manager.workspace_lock import (
    lock_workspace,
    lock_workspace_preparation,
    WorkspaceBusyError,
    PatchTransactionError,
)

BUILD_ID = "a" * 32


def test_lock_before_workspace_exists(tmp_path):
    with lock_workspace_preparation(tmp_path, BUILD_ID) as root:
        assert root == tmp_path / BUILD_ID
        assert not root.exists()


def test_preparation_lock_blocks_second_preparation(tmp_path):
    with lock_workspace_preparation(tmp_path, BUILD_ID):
        with pytest.raises(WorkspaceBusyError):
            with lock_workspace_preparation(tmp_path, BUILD_ID):
                pass


def test_preparation_blocks_existing_workspace_lock(tmp_path):
    with lock_workspace_preparation(tmp_path, BUILD_ID) as root:
        root.mkdir()

        with pytest.raises(WorkspaceBusyError):
            with lock_workspace(root):
                pass

    with lock_workspace(root):
        pass


def test_existing_workspace_blocks_preparation(tmp_path):
    root = tmp_path / BUILD_ID
    root.mkdir()

    with lock_workspace(root):
        with pytest.raises(WorkspaceBusyError):
            with lock_workspace_preparation(tmp_path, BUILD_ID):
                pass


def test_invalid_build_ids(tmp_path):
    for invalid in ("", "../outside", "A" * 32, "a" * 31, None):
        with pytest.raises(PatchTransactionError):
            with lock_workspace_preparation(tmp_path, invalid):
                pass


def test_symlink_target_rejected(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / BUILD_ID).symlink_to(
        target, target_is_directory=True
    )

    with pytest.raises(PatchTransactionError):
        with lock_workspace_preparation(tmp_path, BUILD_ID):
            pass


def test_regular_file_target_rejected(tmp_path):
    (tmp_path / BUILD_ID).write_text("preserve")

    with pytest.raises(PatchTransactionError):
        with lock_workspace_preparation(tmp_path, BUILD_ID):
            pass

    assert (tmp_path / BUILD_ID).read_text() == "preserve"


def test_release_after_exception(tmp_path):
    with pytest.raises(RuntimeError):
        with lock_workspace_preparation(tmp_path, BUILD_ID):
            raise RuntimeError("Simulated preparation failure")

    with lock_workspace_preparation(tmp_path, BUILD_ID):
        pass


def test_cross_process_preparation_lock(tmp_path):
    child = """
import sys
from pathlib import Path
from app.services.patch_manager.workspace_lock import (
    lock_workspace_preparation,
    WorkspaceBusyError,
)

try:
    with lock_workspace_preparation(Path(sys.argv[1]), sys.argv[2]):
        print("ACQUIRED")
except WorkspaceBusyError:
    print("BLOCKED")
"""

    def attempt():
        result = subprocess.run(
            [sys.executable, "-c", child, str(tmp_path), BUILD_ID],
            capture_output=True,
            text=True,
            timeout=10,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    with lock_workspace_preparation(tmp_path, BUILD_ID):
        assert attempt() == "BLOCKED"

    assert attempt() == "ACQUIRED"
