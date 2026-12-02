"""Process and crash tests for scoped workspace exchange."""

import os
import subprocess
import sys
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


CRASH_CHILD = """
import os
import sys

from app.services.patch_manager.workspace_scope import (
    workspace_operation_scope,
    exchange_scoped_workspace,
)

with workspace_operation_scope(sys.argv[1]):
    exchange_scoped_workspace(
        sys.argv[1], sys.argv[2]
    )
    os._exit(73)
"""


@pytest.fixture
def directories(tmp_path):
    root = tmp_path / "workspace"
    staged = tmp_path / "staged"

    root.mkdir()
    staged.mkdir()

    (root / "config.h").write_text("original")
    (staged / "config.h").write_text("candidate")

    return root, staged


def run_child(code, *paths):
    return subprocess.run(
        [
            sys.executable,
            "-c",
            code,
            *map(str, paths),
        ],
        capture_output=True,
        text=True,
        timeout=10,
        env={
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )


def child_attempt(root):
    result = run_child(CHILD, root)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_exchange_blocks_other_process(directories):
    root, staged = directories

    with workspace_operation_scope(root):
        exchange_scoped_workspace(root, staged)

        assert child_attempt(root) == "BLOCKED"
        assert (root / "config.h").read_text() == "candidate"


def test_exchange_releases_process_lock(directories):
    root, staged = directories

    with workspace_operation_scope(root):
        exchange_scoped_workspace(root, staged)
        assert child_attempt(root) == "BLOCKED"

    assert child_attempt(root) == "ACQUIRED"


def test_abrupt_process_exit_releases_lock(directories):
    root, staged = directories

    result = run_child(CRASH_CHILD, root, staged)

    assert result.returncode == 73, result.stderr

    assert (root / "config.h").read_text() == "candidate"
    assert (staged / "config.h").read_text() == "original"

    assert child_attempt(root) == "ACQUIRED"


def test_foreign_thread_cannot_exchange(directories):
    root, staged = directories

    def attempt():
        with pytest.raises(
            PatchTransactionError,
            match="owned operation scope",
        ):
            exchange_scoped_workspace(root, staged)

    with workspace_operation_scope(root):
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(attempt).result(timeout=5)

        assert (root / "config.h").read_text() == "original"
        assert (staged / "config.h").read_text() == "candidate"


def test_repeated_authorized_exchange(directories):
    root, staged = directories

    with workspace_operation_scope(root):
        for expected in (
            "candidate",
            "original",
            "candidate",
            "original",
        ):
            exchange_scoped_workspace(root, staged)

            with workspace_operation_scope(root):
                assert (
                    root / "config.h"
                ).read_text() == expected

            with pytest.raises(WorkspaceBusyError):
                with lock_workspace(root):
                    pytest.fail("Unexpected lock acquisition")

    assert child_attempt(root) == "ACQUIRED"
