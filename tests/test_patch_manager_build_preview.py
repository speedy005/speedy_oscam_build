"""Offline integration tests for reserved patch previews."""

from unittest.mock import Mock

import pytest

from app.api.routes import builds

from app.services.patch_manager.build_preview import (
    preview_build_patches,
)
from app.services.patch_manager.build_access import (
    PatchBuildAccessError,
)
from app.services.patch_manager.selection import (
    PatchSelectionError,
)
from app.services.patch_manager.application import (
    PatchProcessResult,
)

from tests.test_patch_manager_preview import (
    environment,
    simulate_patch,
)


BUILD_ID = "c" * 32
OTHER_ID = "d" * 32


@pytest.fixture(autouse=True)
def clean_reservations():
    for build_id in (BUILD_ID, OTHER_ID):
        builds._release_build_start(build_id)
        builds._release_patch_operation(build_id)

    yield

    for build_id in (BUILD_ID, OTHER_ID):
        builds._release_build_start(build_id)
        builds._release_patch_operation(build_id)


@pytest.fixture
def prepared(environment):
    workspace, patch_dir, selected = environment

    monitor = Mock()
    monitor.get_session.return_value = {
        "status": "running",
        "workspace_path": str(workspace),
    }

    workspaces = Mock()
    workspaces.validate_workspace.return_value = (
        workspace
    )

    return (
        workspace,
        patch_dir,
        selected,
        monitor,
        workspaces,
    )


def run(prepared, runner=simulate_patch, **options):
    (
        workspace,
        patch_dir,
        selected,
        monitor,
        workspaces,
    ) = prepared

    return preview_build_patches(
        BUILD_ID,
        patch_dir,
        selected,
        monitor=monitor,
        workspaces=workspaces,
        reserve=builds._reserve_patch_operation,
        release=builds._release_patch_operation,
        runner=runner,
        **options,
    )


def test_successful_build_preview(prepared):
    result = run(prepared)

    assert result["successful"]
    assert result["build_id"] == BUILD_ID
    assert result["mode"] == "preview"
    assert not result["published"]


def test_build_blocked_during_preview(prepared):
    calls = []

    def runner(plan, dry_run, timeout):
        assert not builds._reserve_build_start(
            BUILD_ID
        )

        calls.append(plan.name)

        return simulate_patch(
            plan, dry_run, timeout
        )

    assert run(prepared, runner)["successful"]
    assert len(calls) == 4


def test_parallel_patch_blocked(prepared):
    def runner(plan, dry_run, timeout):
        assert not builds._reserve_patch_operation(
            BUILD_ID
        )

        return simulate_patch(
            plan, dry_run, timeout
        )

    assert run(prepared, runner)["successful"]


def test_other_workspace_available(prepared):
    def runner(plan, dry_run, timeout):
        assert builds._reserve_build_start(
            OTHER_ID
        )

        builds._release_build_start(OTHER_ID)

        return simulate_patch(
            plan, dry_run, timeout
        )

    assert run(prepared, runner)["successful"]


def test_active_build_blocks_preview(prepared):
    assert builds._reserve_build_start(BUILD_ID)

    runner = Mock()

    with pytest.raises(
        PatchBuildAccessError, match="busy"
    ):
        run(prepared, runner)

    runner.assert_not_called()

    assert not builds._reserve_build_start(
        BUILD_ID
    )


def test_active_patch_blocks_preview(prepared):
    assert builds._reserve_patch_operation(
        BUILD_ID
    )

    runner = Mock()

    with pytest.raises(
        PatchBuildAccessError, match="busy"
    ):
        run(prepared, runner)

    runner.assert_not_called()


def test_reservation_released_after_success(prepared):
    assert run(prepared)["successful"]

    assert builds._reserve_build_start(BUILD_ID)


def test_reservation_released_after_patch_failure(prepared):
    def runner(plan, dry_run, timeout):
        return PatchProcessResult(
            1, stderr=b"Simulated failure"
        )

    result = run(prepared, runner)

    assert not result["successful"]
    assert builds._reserve_build_start(BUILD_ID)


def test_reservation_released_after_invalid_checksum(prepared):
    prepared[2][0]["sha256"] = "0" * 64

    runner = Mock()

    with pytest.raises(PatchSelectionError):
        run(prepared, runner)

    runner.assert_not_called()

    assert builds._reserve_build_start(BUILD_ID)


def test_finished_build_rejected(prepared):
    prepared[3].get_session.return_value[
        "status"
    ] = "success"

    runner = Mock()

    with pytest.raises(
        PatchBuildAccessError, match="not running"
    ):
        run(prepared, runner)

    runner.assert_not_called()

    assert builds._reserve_build_start(BUILD_ID)


def test_original_workspace_unchanged(prepared):
    workspace = prepared[0]

    assert run(prepared)["successful"]

    assert (workspace / "oscam.c").read_bytes() == (
        b"original\n"
    )

    assert sorted(
        item.name for item in workspace.iterdir()
    ) == ["oscam.c"]


def test_repeated_preview(prepared):
    assert run(prepared)["successful"]
    assert run(prepared)["successful"]


def test_timeout_forwarded(prepared):
    def runner(plan, dry_run, timeout):
        assert timeout == 15.0

        return simulate_patch(
            plan, dry_run, timeout
        )

    assert run(
        prepared,
        runner,
        timeout_seconds=15.0,
    )["successful"]


def test_workspace_validation_failure(prepared):
    prepared[4].validate_workspace.side_effect = (
        ValueError("Invalid workspace")
    )

    runner = Mock()

    with pytest.raises(
        ValueError, match="Invalid workspace"
    ):
        run(prepared, runner)

    runner.assert_not_called()

    assert builds._reserve_build_start(BUILD_ID)
