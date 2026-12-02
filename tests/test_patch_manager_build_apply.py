"""Offline tests for transactional build patch application."""

from unittest.mock import Mock
import hashlib

import pytest

from app.api.routes import builds

from app.services.patch_manager.build_apply import (
    apply_build_patches,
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
from app.services.patch_manager.marker import (
    read_patch_marker,
)

from tests.test_patch_manager_build_preview import (
    prepared,
    environment,
    clean_reservations,
    BUILD_ID,
    OTHER_ID,
    simulate_patch,
)


def run(prepared, runner=simulate_patch, **options):
    (
        workspace,
        patch_dir,
        selected,
        monitor,
        workspaces,
    ) = prepared

    return apply_build_patches(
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


def test_successful_application(prepared):
    result = run(prepared)

    assert result["successful"]
    assert result["published"]
    assert result["workspace_modified"]
    assert result["mode"] == "apply"
    assert result["build_id"] == BUILD_ID
    assert result["applied"] == 2


def test_workspace_contains_final_patch(prepared):
    assert run(prepared)["successful"]

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"icam\n"


def test_patch_marker_created(prepared):
    assert run(prepared)["successful"]

    marker = read_patch_marker(prepared[0])

    assert marker is not None

    assert marker.to_dict()["patches"] == (
        prepared[2]
    )


def test_patch_files_unchanged(prepared):
    _, patch_dir, selected, _, _ = prepared

    assert run(prepared)["successful"]

    for item in selected:
        data = (
            patch_dir / item["name"]
        ).read_bytes()

        assert hashlib.sha256(
            data
        ).hexdigest() == item["sha256"]


def test_second_patch_failure_rolls_back(prepared):
    def runner(plan, dry_run, timeout):
        if plan.name == "oscam-icam.patch":
            return PatchProcessResult(
                1, stderr=b"Simulated failure"
            )

        return simulate_patch(
            plan, dry_run, timeout
        )

    result = run(prepared, runner)

    assert not result["successful"]
    assert not result["published"]
    assert not result["workspace_modified"]
    assert result["rolled_back"]

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"original\n"

    assert read_patch_marker(
        prepared[0]
    ) is None


def test_reverse_order_not_published(prepared):
    prepared[2].reverse()

    result = run(prepared)

    assert not result["successful"]
    assert not result["published"]

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"original\n"


def test_changed_checksum_rejected(prepared):
    prepared[2][0]["sha256"] = "0" * 64

    runner = Mock()

    with pytest.raises(PatchSelectionError):
        run(prepared, runner)

    runner.assert_not_called()

    assert (
        prepared[0] / "oscam.c"
    ).read_bytes() == b"original\n"


def test_build_blocked_during_application(prepared):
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


def test_active_build_rejects_application(prepared):
    assert builds._reserve_build_start(BUILD_ID)

    runner = Mock()

    with pytest.raises(
        PatchBuildAccessError, match="busy"
    ):
        run(prepared, runner)

    runner.assert_not_called()


def test_reservation_released_after_success(prepared):
    assert run(prepared)["successful"]

    assert builds._reserve_build_start(BUILD_ID)


def test_reservation_released_after_failure(prepared):
    def runner(plan, dry_run, timeout):
        return PatchProcessResult(
            1, stderr=b"Simulated failure"
        )

    assert not run(
        prepared, runner
    )["successful"]

    assert builds._reserve_build_start(BUILD_ID)


def test_finished_session_rejected(prepared):
    prepared[3].get_session.return_value[
        "status"
    ] = "success"

    runner = Mock()

    with pytest.raises(
        PatchBuildAccessError, match="not running"
    ):
        run(prepared, runner)

    runner.assert_not_called()


def test_other_build_available(prepared):
    def runner(plan, dry_run, timeout):
        assert builds._reserve_build_start(
            OTHER_ID
        )

        builds._release_build_start(OTHER_ID)

        return simulate_patch(
            plan, dry_run, timeout
        )

    assert run(prepared, runner)["successful"]


def test_original_external_source_unchanged(
    prepared, tmp_path
):
    source = tmp_path / "original-source"
    source.mkdir()

    original = source / "oscam.c"
    original.write_bytes(b"original\n")

    assert run(prepared)["successful"]

    assert original.read_bytes() == (
        b"original\n"
    )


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
