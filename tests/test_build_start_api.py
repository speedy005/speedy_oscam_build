from unittest.mock import Mock

import pytest
from fastapi import BackgroundTasks, HTTPException

from app.api.routes import builds
from app.core import config
from app.services.build_engine.config_recovery_storage import (
    make_recovery_record,
    save_recovery_record,
)


BUILD_ID = "a" * 32


@pytest.fixture
def build_session(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config, "BACKUP_DIR", tmp_path / "backups"
    )

    session = {
        "build_id": BUILD_ID,
        "status": "running",
        "workspace_path": "/tmp/test-workspace",
    }

    monitor = Mock()
    monitor.get_session.return_value = session

    coordinator = Mock()
    coordinator.preflight.return_value = Mock(ready=True, errors=[])
    coordinator.recipe.return_value = ["make", "all"]
    coordinator.binary_name.return_value = "oscam-test-vuplus4k_arm"

    monkeypatch.setattr(builds, "monitor", monitor)
    monkeypatch.setattr(builds, "coordinator", coordinator)

    with builds._start_lock:
        builds._pending_starts.clear()
        builds._pending_patch_operations.clear()

    yield monitor, coordinator, session

    with builds._start_lock:
        builds._pending_starts.clear()
        builds._pending_patch_operations.clear()


def test_unknown_build(build_session):
    monitor, _, _ = build_session
    monitor.get_session.side_effect = KeyError("missing")

    with pytest.raises(HTTPException) as error:
        builds.builds_start("missing", BackgroundTasks())

    assert error.value.status_code == 404
    assert "missing" not in builds._pending_starts


def test_missing_workspace(build_session):
    _, _, session = build_session
    session["workspace_path"] = None

    with pytest.raises(HTTPException) as error:
        builds.builds_start(BUILD_ID, BackgroundTasks())

    assert error.value.status_code == 409
    assert BUILD_ID not in builds._pending_starts


def test_failed_preflight(build_session):
    _, coordinator, _ = build_session
    coordinator.preflight.return_value = Mock(
        ready=False,
        errors=["Toolchain nicht bereit"],
    )

    with pytest.raises(HTTPException) as error:
        builds.builds_start(BUILD_ID, BackgroundTasks())

    assert error.value.status_code == 409
    assert "Toolchain nicht bereit" in error.value.detail
    coordinator.preflight.assert_called_once_with(BUILD_ID)
    assert BUILD_ID not in builds._pending_starts


def test_duplicate_start_reservation(build_session):
    tasks = BackgroundTasks()
    response = builds.builds_start(BUILD_ID, tasks)

    assert response["start_accepted"] is True
    assert len(tasks.tasks) == 1

    with pytest.raises(HTTPException) as error:
        builds.builds_start(BUILD_ID, BackgroundTasks())

    assert error.value.status_code == 409


def test_background_build_releases_reservation_on_success(build_session):
    _, coordinator, _ = build_session
    build_id = BUILD_ID

    assert builds._reserve_build_start(build_id)

    builds._execute_background_build(build_id, "oscam-test-vuplus4k_arm")

    coordinator.execute_and_publish.assert_called_once_with(
        build_id, "oscam-test-vuplus4k_arm"
    )
    assert build_id not in builds._pending_starts


def test_background_build_records_failure_and_releases_reservation(build_session):
    monitor, coordinator, session = build_session
    build_id = BUILD_ID

    coordinator.execute_and_publish.side_effect = RuntimeError("Simulierter Fehler")
    assert builds._reserve_build_start(build_id)

    builds._execute_background_build(build_id, "oscam-test-vuplus4k_arm")

    monitor.finish.assert_called_once()
    assert monitor.finish.call_args.args == (build_id,)
    assert monitor.finish.call_args.kwargs["success"] is False
    assert "Simulierter Fehler" in monitor.finish.call_args.kwargs["message"]
    assert build_id not in builds._pending_starts


def test_background_build_releases_reservation_if_failure_recording_fails(
    build_session,
):
    monitor, coordinator, _ = build_session
    build_id = BUILD_ID

    coordinator.execute_and_publish.side_effect = RuntimeError("Buildfehler")
    monitor.finish.side_effect = OSError("Logdatei nicht beschreibbar")

    assert builds._reserve_build_start(build_id)

    builds._execute_background_build(build_id, "oscam-test-vuplus4k_arm")

    assert build_id not in builds._pending_starts


def test_start_rejected_during_runner_shutdown(build_session, monkeypatch):
    """The API must reject new builds once runner shutdown has begun."""
    monitor, coordinator, _ = build_session

    with builds.runner._lock:
        previous = builds.runner._shutting_down
        builds.runner._shutting_down = True

    try:
        with pytest.raises(HTTPException) as error:
            builds.builds_start(BUILD_ID, BackgroundTasks())

        assert error.value.status_code == 503
        assert "shutting down" in error.value.detail
        assert BUILD_ID not in builds._pending_starts

        monitor.get_session.assert_not_called()
        coordinator.preflight.assert_not_called()
        coordinator.recipe.assert_not_called()
    finally:
        with builds.runner._lock:
            builds.runner._shutting_down = previous


def test_start_passes_generated_binary_name_to_background(build_session):
    _, coordinator, _ = build_session
    tasks = BackgroundTasks()

    response = builds.builds_start(BUILD_ID, tasks)

    assert response["start_accepted"] is True
    coordinator.binary_name.assert_called_once_with(BUILD_ID)
    assert len(tasks.tasks) == 1
    assert tasks.tasks[0].args == (
        BUILD_ID,
        "oscam-test-vuplus4k_arm",
    )


def test_start_releases_reservation_on_binary_name_error(build_session):
    _, coordinator, _ = build_session
    coordinator.binary_name.side_effect = ValueError(
        "Die OSCam-Version konnte nicht gelesen werden."
    )
    tasks = BackgroundTasks()

    with pytest.raises(HTTPException) as error:
        builds.builds_start(BUILD_ID, tasks)

    assert error.value.status_code == 409
    assert "OSCam-Version" in error.value.detail
    assert BUILD_ID not in builds._pending_starts
    assert len(tasks.tasks) == 0
    coordinator.execute_and_publish.assert_not_called()


@pytest.mark.parametrize("state", ["pending", "corrupt"])
def test_start_blocks_unresolved_recovery(
    build_session, state
):
    _, coordinator, _ = build_session

    root = (
        config.BACKUP_DIR
        / "configuration"
        / "recovery"
    )

    if state == "pending":
        record = make_recovery_record(
            build_id=BUILD_ID,
            backup_id="b" * 64,
            original_sha256="c" * 64,
            rules_sha256="d" * 64,
            recipe_sha256="e" * 64,
            candidate_sha256="f" * 64,
        )
        save_recovery_record(root, record)
    else:
        root.mkdir(parents=True)
        (root / f"{BUILD_ID}.json").write_text(
            "{invalid",
            encoding="utf-8",
        )

    marker = root / f"{BUILD_ID}.json"
    original = marker.read_bytes()
    tasks = BackgroundTasks()

    with pytest.raises(HTTPException) as error:
        builds.builds_start(BUILD_ID, tasks)

    assert error.value.status_code == 409
    assert "recovery" in error.value.detail.lower()
    assert BUILD_ID not in builds._pending_starts
    assert not tasks.tasks

    coordinator.preflight.assert_not_called()
    coordinator.binary_name.assert_not_called()
    coordinator.recipe.assert_not_called()
    coordinator.execute_and_publish.assert_not_called()

    assert marker.read_bytes() == original


def test_start_blocked_by_patch_reservation(build_session):
    _, coordinator, _ = build_session
    assert builds._reserve_patch_operation(BUILD_ID)

    try:
        tasks = BackgroundTasks()

        with pytest.raises(HTTPException) as error:
            builds.builds_start(BUILD_ID, tasks)

        assert error.value.status_code == 409
        assert not tasks.tasks
        coordinator.preflight.assert_not_called()
        assert BUILD_ID in builds._pending_patch_operations
    finally:
        builds._release_patch_operation(BUILD_ID)


@pytest.mark.parametrize("operation", ["start", "patch"])
def test_prepare_blocked_by_existing_reservation(
    build_session, operation
):
    _, coordinator, _ = build_session

    if operation == "start":
        reserve = builds._reserve_build_start
        release = builds._release_build_start
    else:
        reserve = builds._reserve_patch_operation
        release = builds._release_patch_operation

    assert reserve(BUILD_ID)

    try:
        with pytest.raises(HTTPException) as error:
            builds.builds_prepare(BUILD_ID)

        assert error.value.status_code == 409
        coordinator.prepare.assert_not_called()

        assert not builds._reserve_build_start(BUILD_ID)
        assert not builds._reserve_patch_operation(BUILD_ID)
    finally:
        release(BUILD_ID)


def test_prepare_holds_and_releases_reservation(
    build_session
):
    _, coordinator, session = build_session

    def prepare(build_id):
        assert build_id == BUILD_ID
        assert BUILD_ID in builds._pending_starts
        assert not builds._reserve_build_start(BUILD_ID)
        assert not builds._reserve_patch_operation(BUILD_ID)
        return session

    coordinator.prepare.side_effect = prepare

    result = builds.builds_prepare(BUILD_ID)

    assert result["build_id"] == BUILD_ID
    assert result["workspace_prepared"] is True
    assert BUILD_ID not in builds._pending_starts


@pytest.mark.parametrize(
    "failure, status_code",
    [
        (ValueError("Preparation rejected"), 409),
        (OSError("Storage unavailable"), 500),
    ],
)
def test_prepare_releases_reservation_on_failure(
    build_session, failure, status_code
):
    _, coordinator, _ = build_session
    coordinator.prepare.side_effect = failure

    with pytest.raises(HTTPException) as error:
        builds.builds_prepare(BUILD_ID)

    assert error.value.status_code == status_code
    assert BUILD_ID not in builds._pending_starts
    assert builds._reserve_patch_operation(BUILD_ID)
    builds._release_patch_operation(BUILD_ID)
