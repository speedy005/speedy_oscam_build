"""Verify safe permission normalization in staging."""

from dataclasses import replace

import pytest

from app.services.patch_manager.application import (
    _verify_staged_backup_snapshot,
)
from app.services.patch_manager.integrity import (
    snapshot_workspace,
    WorkspaceSnapshot,
)
from app.services.patch_manager.transaction import (
    PatchTransactionError,
    stage_patch_workspace,
)


@pytest.mark.parametrize(
    "mode",
    [0o644, 0o755, 0o600, 0o640, 0o750],
)
def test_safe_copy_permissions(tmp_path, mode):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    file = workspace / "oscam.c"
    file.write_bytes(b"original")
    file.chmod(mode)

    original = snapshot_workspace(workspace)

    with stage_patch_workspace(workspace) as staged:
        copied = snapshot_workspace(staged)

        _verify_staged_backup_snapshot(
            original, copied
        )

        entry = next(
            item for item in copied.entries
            if item.path == "oscam.c"
        )

        assert entry.mode == (
            0o600 | (mode & 0o111)
        )

    assert snapshot_workspace(workspace) == original


@pytest.mark.parametrize(
    "change",
    ["content", "mode", "extra", "missing"],
)
def test_manipulated_copy_rejected(tmp_path, change):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    file = workspace / "oscam.c"
    file.write_bytes(b"original")
    file.chmod(0o644)

    original = snapshot_workspace(workspace)

    with stage_patch_workspace(workspace) as staged:
        target = staged / "oscam.c"

        if change == "content":
            target.write_bytes(b"modified")

        elif change == "mode":
            target.chmod(0o777)

        elif change == "extra":
            (staged / "unexpected").write_bytes(b"x")

        elif change == "missing":
            target.unlink()

        with pytest.raises(
            PatchTransactionError,
            match="Staged workspace",
        ):
            _verify_staged_backup_snapshot(
                original,
                snapshot_workspace(staged),
            )

    assert snapshot_workspace(workspace) == original
