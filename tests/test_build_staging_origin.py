"""Staging origin and lifecycle security tests."""

from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import sys

import pytest

from app.services.patch_manager.transaction import (
    PatchTransactionError,
    stage_patch_workspace,
    require_registered_staging,
    _staging_registry,
)
from app.services.patch_manager.workspace_scope import (
    workspace_operation_scope,
    exchange_scoped_workspace,
)


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "config.h").write_text("original")
    return root


def test_real_staging_registered(workspace):
    with stage_patch_workspace(workspace) as staged:
        require_registered_staging(workspace, staged)


def test_forged_staging_rejected(workspace):
    container = workspace.parent / ".patch-transaction-fake"
    container.mkdir()
    staged = container / "workspace"
    staged.mkdir()
    (staged / "config.h").write_text("candidate")

    with workspace_operation_scope(workspace):
        with pytest.raises(
            PatchTransactionError,
            match="Unregistered or changed",
        ):
            exchange_scoped_workspace(workspace, staged)

    assert (workspace / "config.h").read_text() == "original"
    assert (staged / "config.h").read_text() == "candidate"


def test_wrong_workspace_rejected(workspace):
    other = workspace.parent / "other"
    other.mkdir()

    with stage_patch_workspace(workspace) as staged:
        with pytest.raises(PatchTransactionError):
            require_registered_staging(other, staged)


def test_replaced_staging_rejected(workspace):
    with stage_patch_workspace(workspace) as staged:
        staged.rename(staged.parent / "old")
        staged.mkdir()

        with pytest.raises(PatchTransactionError):
            require_registered_staging(workspace, staged)


def test_replaced_original_rejected(workspace):
    with stage_patch_workspace(workspace) as staged:
        workspace.rename(workspace.parent / "old")
        workspace.mkdir()

        with pytest.raises(PatchTransactionError):
            require_registered_staging(workspace, staged)


def test_registration_removed_after_success(workspace):
    with stage_patch_workspace(workspace) as staged:
        key = str(staged)
        assert key in _staging_registry()

    assert key not in _staging_registry()
    assert not staged.parent.exists()


def test_registration_removed_after_error(workspace):
    with pytest.raises(RuntimeError):
        with stage_patch_workspace(workspace) as staged:
            key = str(staged)
            raise RuntimeError("Simulated failure")

    assert key not in _staging_registry()
    assert not staged.parent.exists()


def test_foreign_thread_rejected(workspace):
    def attempt(staged):
        with pytest.raises(PatchTransactionError):
            require_registered_staging(workspace, staged)

    with stage_patch_workspace(workspace) as staged:
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(attempt, staged).result(timeout=5)


def test_foreign_process_rejected(workspace):
    code = """
import sys
from app.services.patch_manager.transaction import (
    require_registered_staging,
    PatchTransactionError,
)

try:
    require_registered_staging(sys.argv[1], sys.argv[2])
except PatchTransactionError:
    print("BLOCKED")
else:
    print("UNEXPECTED")
"""

    with stage_patch_workspace(workspace) as staged:
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                code,
                str(workspace),
                str(staged),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            env={
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )

        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "BLOCKED"


def test_nested_staging_independent(workspace):
    with stage_patch_workspace(workspace) as first:
        with stage_patch_workspace(workspace) as second:
            assert first != second
            require_registered_staging(workspace, first)
            require_registered_staging(workspace, second)

        require_registered_staging(workspace, first)


def test_staging_lock_file_cleaned(workspace):
    with workspace_operation_scope(workspace):
        with stage_patch_workspace(workspace) as staged:
            container = staged.parent

            (staged / "config.h").write_text("candidate")

            exchange_scoped_workspace(workspace, staged)

            assert len(
                list(container.glob(".workspace-*.lock"))
            ) == 1

        assert not container.exists()

    assert (workspace / "config.h").read_text() == "candidate"
