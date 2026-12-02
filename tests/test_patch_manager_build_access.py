"""Offline tests for shared build and patch reservations."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

import pytest

from app.api.routes import builds
from app.services.patch_manager.build_access import (
    patch_build_access,
    PatchBuildAccessError,
)


BUILD_ID = "a" * 32
OTHER_ID = "b" * 32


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
def environment(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    monitor = Mock()
    monitor.get_session.return_value = {
        "status": "running",
        "workspace_path": str(workspace),
    }

    workspaces = Mock()
    workspaces.validate_workspace.return_value = (
        workspace
    )

    return workspace, monitor, workspaces


def access(environment, build_id=BUILD_ID):
    _, monitor, workspaces = environment

    return patch_build_access(
        build_id,
        monitor=monitor,
        workspaces=workspaces,
        reserve=builds._reserve_patch_operation,
        release=builds._release_patch_operation,
    )


def test_build_blocks_patch():
    assert builds._reserve_build_start(BUILD_ID)

    assert not builds._reserve_patch_operation(
        BUILD_ID
    )


def test_patch_blocks_build():
    assert builds._reserve_patch_operation(BUILD_ID)

    assert not builds._reserve_build_start(
        BUILD_ID
    )


def test_duplicate_patch_blocked():
    assert builds._reserve_patch_operation(BUILD_ID)

    assert not builds._reserve_patch_operation(
        BUILD_ID
    )


def test_duplicate_build_blocked():
    assert builds._reserve_build_start(BUILD_ID)

    assert not builds._reserve_build_start(
        BUILD_ID
    )


def test_different_workspaces_independent():
    assert builds._reserve_build_start(BUILD_ID)

    assert builds._reserve_patch_operation(
        OTHER_ID
    )


def test_release_build_allows_patch():
    assert builds._reserve_build_start(BUILD_ID)

    builds._release_build_start(BUILD_ID)

    assert builds._reserve_patch_operation(
        BUILD_ID
    )


def test_release_patch_allows_build():
    assert builds._reserve_patch_operation(BUILD_ID)

    builds._release_patch_operation(BUILD_ID)

    assert builds._reserve_build_start(
        BUILD_ID
    )


def test_context_reserves_workspace(environment):
    workspace, _, _ = environment

    with access(environment) as result:
        assert result == workspace

        assert not builds._reserve_build_start(
            BUILD_ID
        )

    assert builds._reserve_build_start(BUILD_ID)


def test_context_releases_after_exception(environment):
    with pytest.raises(RuntimeError):
        with access(environment):
            raise RuntimeError("Simulated failure")

    assert builds._reserve_build_start(BUILD_ID)


def test_busy_workspace_rejected(environment):
    assert builds._reserve_build_start(BUILD_ID)

    with pytest.raises(
        PatchBuildAccessError, match="busy"
    ):
        with access(environment):
            pytest.fail("Busy workspace accepted")

    assert not builds._reserve_build_start(
        BUILD_ID
    )


@pytest.mark.parametrize(
    "status",
    ["success", "failed", "cancelled", "interrupted"],
)
def test_finished_session_rejected(environment, status):
    _, monitor, _ = environment

    monitor.get_session.return_value["status"] = (
        status
    )

    with pytest.raises(
        PatchBuildAccessError, match="not running"
    ):
        with access(environment):
            pytest.fail("Finished session accepted")

    assert builds._reserve_build_start(BUILD_ID)


def test_unprepared_workspace_rejected(environment):
    _, monitor, _ = environment

    monitor.get_session.return_value[
        "workspace_path"
    ] = None

    with pytest.raises(
        PatchBuildAccessError, match="not prepared"
    ):
        with access(environment):
            pytest.fail("Missing workspace accepted")

    assert builds._reserve_build_start(BUILD_ID)


def test_unknown_session_releases_lock(environment):
    _, monitor, _ = environment

    monitor.get_session.side_effect = KeyError(
        BUILD_ID
    )

    with pytest.raises(KeyError):
        with access(environment):
            pytest.fail("Unknown session accepted")

    assert builds._reserve_build_start(BUILD_ID)


def test_validation_failure_releases_lock(environment):
    _, _, workspaces = environment

    workspaces.validate_workspace.side_effect = (
        ValueError("Invalid workspace")
    )

    with pytest.raises(ValueError):
        with access(environment):
            pytest.fail("Invalid workspace accepted")

    assert builds._reserve_build_start(BUILD_ID)


@pytest.mark.parametrize(
    "build_id",
    ["", "../outside", "A" * 32, None, "a" * 31],
)
def test_invalid_build_id(environment, build_id):
    _, monitor, _ = environment

    with pytest.raises(
        PatchBuildAccessError, match="Invalid build ID"
    ):
        with access(environment, build_id):
            pytest.fail("Invalid build ID accepted")

    monitor.get_session.assert_not_called()


def test_concurrent_build_and_patch():
    barrier = Barrier(2)

    def attempt(reserve):
        barrier.wait(timeout=5)
        return reserve(BUILD_ID)

    with ThreadPoolExecutor(max_workers=2) as pool:
        build = pool.submit(
            attempt, builds._reserve_build_start
        )

        patch = pool.submit(
            attempt, builds._reserve_patch_operation
        )

        results = [
            build.result(timeout=10),
            patch.result(timeout=10),
        ]

    assert sorted(results) == [False, True]


def test_concurrent_patch_operations():
    barrier = Barrier(2)

    def attempt():
        barrier.wait(timeout=5)

        return builds._reserve_patch_operation(
            BUILD_ID
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(attempt)
        second = pool.submit(attempt)

        results = [
            first.result(timeout=10),
            second.result(timeout=10),
        ]

    assert sorted(results) == [False, True]
