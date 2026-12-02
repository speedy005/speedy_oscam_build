"""Offline tests for mandatory pre-patch backups."""

from unittest.mock import Mock

import pytest

from app.api.routes import builds

from app.services.patch_manager import backed_apply

from app.services.patch_manager.backed_apply import (
    apply_build_patches_with_backup,
)
from app.services.patch_manager.automatic_backup import (
    ensure_patch_backup,
)
from app.services.patch_manager.backup import (
    PatchBackupError,
)
from app.services.patch_manager.application import (
    PatchProcessResult,
)
from app.services.patch_manager.selection import (
    PatchSelectionError,
)

from tests.test_patch_manager_build_preview import (
    prepared,
    environment,
    clean_reservations,
    BUILD_ID,
    simulate_patch,
)


@pytest.fixture
def ready(prepared, tmp_path):
    destination = tmp_path / "backups"
    destination.mkdir()

    prepared[3].get_session.return_value.update({
        "source_id": "test-oscam",
        "source_commit": "abcdef12",
        "source_commit_full": "abcdef12" + "a" * 32,
        "source_sha256": "b" * 64,
    })

    return prepared, destination


def run(ready, runner=simulate_patch):
    prepared, destination = ready

    (
        workspace,
        patch_dir,
        selected,
        monitor,
        workspaces,
    ) = prepared

    return apply_build_patches_with_backup(
        BUILD_ID,
        patch_dir,
        selected,
        backup_dir=destination,
        monitor=monitor,
        workspaces=workspaces,
        reserve=builds._reserve_patch_operation,
        release=builds._release_patch_operation,
        runner=runner,
    )


def backup_only(ready):
    prepared, destination = ready

    return ensure_patch_backup(
        prepared[0],
        destination,
        prepared[3].get_session.return_value,
    )


def test_backup_created_before_application(ready):
    prepared, destination = ready

    def runner(plan, dry_run, timeout):
        backups = [
            path for path in destination.iterdir()
            if not path.name.startswith(".")
        ]

        assert len(backups) == 1

        assert (
            backups[0] / "workspace" / "oscam.c"
        ).read_bytes() == b"original\n"

        return simulate_patch(
            plan, dry_run, timeout
        )

    assert run(ready, runner)["successful"]


def test_successful_application_with_backup(ready):
    prepared, destination = ready

    result = run(ready)

    assert result["successful"]
    assert result["published"]

    backup = result["backup"]

    assert not backup["reused"]
    assert len(backup["backup_id"]) == 64

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"icam\n"

    assert (
        destination
        / backup["backup_id"]
        / "workspace"
        / "oscam.c"
    ).read_bytes() == b"original\n"


def test_backup_reused(ready):
    first = backup_only(ready)
    second = backup_only(ready)

    assert not first["reused"]
    assert second["reused"]

    assert first["backup_id"] == second["backup_id"]


def test_application_reuses_existing_backup(ready):
    first = backup_only(ready)

    result = run(ready)

    assert result["successful"]
    assert result["backup"]["reused"]

    assert result["backup"]["backup_id"] == (
        first["backup_id"]
    )


def test_full_git_revision_preferred(ready):
    backup = backup_only(ready)

    assert backup["revision"] == (
        "abcdef12" + "a" * 32
    )


def test_short_git_revision_fallback(ready):
    prepared, _ = ready

    prepared[3].get_session.return_value[
        "source_commit_full"
    ] = None

    assert backup_only(ready)["revision"] == (
        "abcdef12"
    )


def test_local_source_fingerprint(ready):
    prepared, _ = ready

    session = prepared[3].get_session.return_value

    session["source_commit"] = None
    session["source_commit_full"] = None

    assert backup_only(ready)["revision"] == (
        "sha256-" + "b" * 64
    )


def test_missing_revision_blocks_application(ready):
    prepared, _ = ready

    session = prepared[3].get_session.return_value

    session["source_commit"] = None
    session["source_commit_full"] = None
    session["source_sha256"] = None

    runner = Mock()

    with pytest.raises(
        PatchBackupError, match="Missing source revision"
    ):
        run(ready, runner)

    runner.assert_not_called()

    assert builds._reserve_build_start(BUILD_ID)


def test_backup_failure_blocks_application(
    ready, monkeypatch
):
    prepared, _ = ready

    def fail(*args, **kwargs):
        raise PatchBackupError(
            "Simulated backup failure"
        )

    monkeypatch.setattr(
        backed_apply,
        "ensure_patch_backup",
        fail,
    )

    runner = Mock()

    with pytest.raises(PatchBackupError):
        run(ready, runner)

    runner.assert_not_called()

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"original\n"

    assert builds._reserve_build_start(BUILD_ID)


def test_backup_preserved_after_patch_failure(ready):
    prepared, destination = ready

    def runner(plan, dry_run, timeout):
        return PatchProcessResult(
            1, stderr=b"Simulated failure"
        )

    result = run(ready, runner)

    assert not result["successful"]
    assert not result["published"]

    backup = result["backup"]

    assert (
        destination
        / backup["backup_id"]
        / "workspace"
        / "oscam.c"
    ).read_bytes() == b"original\n"

    assert builds._reserve_build_start(BUILD_ID)


def test_invalid_selection_creates_no_backup(ready):
    prepared, destination = ready

    prepared[2][0]["sha256"] = "0" * 64

    runner = Mock()

    with pytest.raises(PatchSelectionError):
        run(ready, runner)

    runner.assert_not_called()
    assert list(destination.iterdir()) == []


def test_reservation_held_during_backup(
    ready, monkeypatch
):
    original = backed_apply.ensure_patch_backup

    def checked(*args, **kwargs):
        assert not builds._reserve_build_start(
            BUILD_ID
        )

        return original(*args, **kwargs)

    monkeypatch.setattr(
        backed_apply,
        "ensure_patch_backup",
        checked,
    )

    assert run(ready)["successful"]


def test_corrupted_backup_rejected(ready):
    prepared, destination = ready

    backup = backup_only(ready)

    (
        destination
        / backup["backup_id"]
        / "workspace"
        / "oscam.c"
    ).write_bytes(b"corrupted\n")

    runner = Mock()

    with pytest.raises(PatchBackupError):
        run(ready, runner)

    runner.assert_not_called()

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"original\n"


def test_backup_remains_independent(ready):
    prepared, destination = ready

    result = run(ready)

    (prepared[0] / "oscam.c").write_bytes(
        b"later changes\n"
    )

    assert (
        destination
        / result["backup"]["backup_id"]
        / "workspace"
        / "oscam.c"
    ).read_bytes() == b"original\n"
