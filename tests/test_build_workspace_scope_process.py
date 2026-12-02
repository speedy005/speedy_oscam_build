"""Cross-process workspace locking tests."""

import os
import subprocess
import sys

import pytest

from app.services.patch_manager.workspace_scope import (
    workspace_operation_scope,
)


CHILD = """
import sys

from app.services.patch_manager.workspace_scope import (
    workspace_operation_scope,
)
from app.services.patch_manager.workspace_lock import (
    WorkspaceBusyError,
)

try:
    with workspace_operation_scope(sys.argv[1]):
        print("ACQUIRED")
except WorkspaceBusyError:
    print("BLOCKED")
"""


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    return root


def child_attempt(workspace):
    result = subprocess.run(
        [sys.executable, "-c", CHILD, str(workspace)],
        capture_output=True,
        text=True,
        timeout=10,
        env={
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )

    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_other_process_blocked(workspace):
    with workspace_operation_scope(workspace):
        assert child_attempt(workspace) == "BLOCKED"


def test_nested_scope_blocks_other_process(workspace):
    with workspace_operation_scope(workspace):
        with workspace_operation_scope(workspace):
            assert child_attempt(workspace) == "BLOCKED"


def test_inner_exit_preserves_process_lock(workspace):
    with workspace_operation_scope(workspace):
        with workspace_operation_scope(workspace):
            pass

        assert child_attempt(workspace) == "BLOCKED"


def test_outer_exit_allows_other_process(workspace):
    with workspace_operation_scope(workspace):
        assert child_attempt(workspace) == "BLOCKED"

    assert child_attempt(workspace) == "ACQUIRED"


def test_exception_allows_other_process(workspace):
    with pytest.raises(RuntimeError):
        with workspace_operation_scope(workspace):
            raise RuntimeError("Simulated failure")

    assert child_attempt(workspace) == "ACQUIRED"
