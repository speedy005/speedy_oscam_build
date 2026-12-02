"""Verify that patch application matches its backup."""

from unittest.mock import Mock

import pytest

from app.api.routes import builds
from app.services.patch_manager import backed_apply
from app.services.patch_manager.backup import (
    snapshot_digest,
)
from app.services.patch_manager.integrity import (
    snapshot_workspace,
)
from app.services.patch_manager.preview import (
    apply_patch_selection,
)
from app.services.patch_manager.transaction import (
    PatchTransactionError,
)

from tests.test_patch_manager_apply_api import (
    ready,
    api,
    prepared,
    environment,
    clean_reservations,
    simulate_patch,
    BUILD_ID,
    URL,
)


def test_matching_snapshot_allowed(ready):
    client, prepared, destination = ready

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 200
    assert response.json()["successful"]
    assert response.json()["published"]


@pytest.mark.parametrize(
    "change",
    ["content", "new_file", "new_directory", "removed_file"],
)
def test_workspace_changed_after_backup(
    ready, monkeypatch, change
):
    client, prepared, destination = ready

    workspace = prepared[0]
    original = backed_apply.ensure_patch_backup

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)

        if change == "content":
            (workspace / "oscam.c").write_bytes(
                b"external modification"
            )

        elif change == "new_file":
            (workspace / "external.txt").write_text(
                "external"
            )

        elif change == "new_directory":
            (workspace / "external").mkdir()

        elif change == "removed_file":
            (workspace / "oscam.c").unlink()

        return result

    monkeypatch.setattr(
        backed_apply,
        "ensure_patch_backup",
        changed,
    )

    runner = Mock()

    monkeypatch.setattr(
        builds, "run_patch_process", runner
    )

    response = client.post(
        URL, json={"patches": prepared[2]}
    )

    assert response.status_code == 422

    runner.assert_not_called()

    assert "verified backup" in (
        response.json()["detail"]
    )

    backups = list(destination.iterdir())
    assert len(backups) == 1

    assert (
        backups[0] / "workspace" / "oscam.c"
    ).read_bytes() == b"original\n"

    assert builds._reserve_build_start(BUILD_ID)


def test_wrong_snapshot_rejected(ready):
    _, prepared, _ = ready

    runner = Mock()

    with pytest.raises(
        PatchTransactionError,
        match="verified backup",
    ):
        apply_patch_selection(
            prepared[0],
            prepared[1],
            prepared[2],
            runner=runner,
            expected_snapshot_sha256="0" * 64,
        )

    runner.assert_not_called()

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"original\n"


@pytest.mark.parametrize(
    "invalid",
    [True, 123, "", "a" * 63, "A" * 64],
)
def test_invalid_snapshot_checksum(ready, invalid):
    _, prepared, _ = ready

    runner = Mock()

    with pytest.raises(PatchTransactionError):
        apply_patch_selection(
            prepared[0],
            prepared[1],
            prepared[2],
            runner=runner,
            expected_snapshot_sha256=invalid,
        )

    runner.assert_not_called()


def test_valid_snapshot_checksum(ready):
    _, prepared, _ = ready

    checksum = snapshot_digest(
        snapshot_workspace(prepared[0])
    )

    result = apply_patch_selection(
        prepared[0],
        prepared[1],
        prepared[2],
        runner=simulate_patch,
        expected_snapshot_sha256=checksum,
    )

    assert result["successful"]
    assert result["published"]

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"icam\n"


def test_staged_snapshot_changed(
    ready, monkeypatch
):
    from contextlib import contextmanager
    from app.services.patch_manager import application

    _, prepared, _ = ready

    checksum = snapshot_digest(
        snapshot_workspace(prepared[0])
    )

    original = application.stage_patch_workspace

    @contextmanager
    def changed(workspace):
        with original(workspace) as staged:
            (staged / "oscam.c").write_bytes(
                b"changed staging"
            )
            yield staged

    monkeypatch.setattr(
        application,
        "stage_patch_workspace",
        changed,
    )

    runner = Mock()

    with pytest.raises(
        PatchTransactionError,
        match="Staged workspace",
    ):
        apply_patch_selection(
            prepared[0],
            prepared[1],
            prepared[2],
            runner=runner,
            expected_snapshot_sha256=checksum,
        )

    runner.assert_not_called()

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"original\n"
