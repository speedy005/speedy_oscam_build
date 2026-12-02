"""Persistent update controller integration regression."""

from dataclasses import replace

import pytest

from updater.check_controller import (
    UpdateCheckController,
    UpdateCheckError,
    UpdateCheckSettings,
)

from updater.check_storage import (
    STATE_NAME,
    UpdateCheckState,
    UpdateCheckStorageError,
    read_check_state,
    write_check_state,
)

from updater.release_identity import ReleaseIdentity

from updater.persistent_check import (
    CHECK_LOCK_NAME,
    PersistentCheckError,
    persistent_check_lock,
    run_persistent_check,
)


@pytest.fixture
def control(tmp_path):
    root = tmp_path / "update-control"
    root.mkdir(mode=0o700)
    return root


@pytest.fixture
def installed():
    return ReleaseIdentity(
        version="1.0.0",
        tag="v1.0.0",
        commit_sha="a" * 40,
        manifest_sha256="b" * 64,
    )


@pytest.fixture
def available():
    return ReleaseIdentity(
        version="1.1.0",
        tag="v1.1.0",
        commit_sha="c" * 40,
        manifest_sha256="d" * 64,
    )


def forbidden_provider():
    pytest.fail("Provider must not be called.")


def run(
    control,
    installed,
    provider,
    *,
    trigger="startup",
    now=100000,
):
    result = run_persistent_check(
        control,
        installed,
        trigger=trigger,
        now=now,
        simulated_provider=provider,
        simulate=True,
    )

    assert result.simulated is True
    assert result.network_performed is False
    assert result.update_authorized is False
    assert result.production_authorized is False

    return result


def test_initial_check_persisted(
    control, installed, available
):
    result = run(
        control,
        installed,
        lambda: available,
    )

    assert result.status == "update_available"

    state = read_check_state(control)

    assert state.last_attempt == 100000
    assert state.last_success == 100000


def test_interval_survives_new_controller(
    control, installed, available
):
    run(control, installed, lambda: available)

    before = read_check_state(control)

    result = run(
        control,
        installed,
        forbidden_provider,
        now=100001,
    )

    assert result.status == "check_not_due"
    assert read_check_state(control) == before


def test_due_check_after_restart(
    control, installed, available
):
    run(control, installed, lambda: available)

    result = run(
        control,
        installed,
        lambda: available,
        now=186400,
    )

    assert result.status == "update_available"

    state = read_check_state(control)

    assert state.last_attempt == 186400
    assert state.last_success == 186400


def test_manual_check_after_restart(
    control, installed, available
):
    run(control, installed, lambda: available)

    result = run(
        control,
        installed,
        lambda: available,
        trigger="manual",
        now=100001,
    )

    assert result.status == "update_available"
    assert read_check_state(control).last_success == 100001


def test_persistent_automatic_disabled(
    control, installed
):
    state = UpdateCheckState(
        settings=UpdateCheckSettings(
            automatic_enabled=False,
        )
    )

    write_check_state(
        control,
        state,
        expected_previous=None,
    )

    result = run(
        control,
        installed,
        forbidden_provider,
    )

    assert result.status == "automatic_check_disabled"
    assert read_check_state(control) == state


def test_manual_with_persistent_disabled_setting(
    control, installed, available
):
    state = UpdateCheckState(
        settings=UpdateCheckSettings(
            automatic_enabled=False,
        )
    )

    write_check_state(
        control,
        state,
        expected_previous=None,
    )

    result = run(
        control,
        installed,
        lambda: available,
        trigger="manual",
    )

    assert result.status == "update_available"

    updated = read_check_state(control)

    assert updated.settings == state.settings
    assert updated.last_success == 100000


def test_failed_attempt_persisted(
    control, installed
):
    result = run(
        control,
        installed,
        lambda: None,
    )

    assert result.status == "check_failed"

    state = read_check_state(control)

    assert state.last_attempt == 100000
    assert state.last_success is None


def test_failure_preserves_previous_success(
    control, installed, available
):
    run(control, installed, lambda: available)

    result = run(
        control,
        installed,
        lambda: None,
        trigger="manual",
        now=100001,
    )

    assert result.status == "check_failed"

    state = read_check_state(control)

    assert state.last_attempt == 100001
    assert state.last_success == 100000


def test_clock_regression_after_restart(
    control, installed, available
):
    run(control, installed, lambda: available)

    before = read_check_state(control)

    result = run(
        control,
        installed,
        forbidden_provider,
        trigger="manual",
        now=99999,
    )

    assert result.status == "clock_regression"
    assert read_check_state(control) == before


def test_shared_lock_blocks_second_check(
    control, installed
):
    with persistent_check_lock(control):
        result = run(
            control,
            installed,
            forbidden_provider,
        )

    assert result.status == "check_in_progress"
    assert read_check_state(control) is None


def test_lock_released_after_failure(
    control, installed, available
):
    run(control, installed, lambda: None)

    result = run(
        control,
        installed,
        lambda: available,
        trigger="manual",
        now=100001,
    )

    assert result.status == "update_available"


def test_corrupt_state_blocks_provider(
    control, installed
):
    path = control / STATE_NAME
    path.write_bytes(b"invalid")
    path.chmod(0o600)

    with pytest.raises(UpdateCheckStorageError):
        run(
            control,
            installed,
            forbidden_provider,
        )

    assert path.read_bytes() == b"invalid"


@pytest.mark.parametrize(
    "channel,status",
    [
        ("stable", "prerelease_excluded"),
        ("preview", "update_available"),
    ],
)
def test_persistent_channel(
    control, installed, available, channel, status
):
    write_check_state(
        control,
        UpdateCheckState(
            settings=UpdateCheckSettings(
                channel=channel,
            )
        ),
        expected_previous=None,
    )

    result = run(
        control,
        installed,
        lambda: replace(
            available,
            version="1.1.0rc1",
            tag="v1.1.0rc1",
        ),
    )

    assert result.status == status


def test_unsafe_lock_permissions(
    control, installed
):
    path = control / CHECK_LOCK_NAME
    path.touch()
    path.chmod(0o644)

    with pytest.raises(PersistentCheckError):
        run(
            control,
            installed,
            forbidden_provider,
        )


def test_unsafe_lock_symlink(
    control, installed, tmp_path
):
    external = tmp_path / "external"
    external.write_bytes(b"unchanged")

    (control / CHECK_LOCK_NAME).symlink_to(external)

    with pytest.raises(OSError):
        run(
            control,
            installed,
            forbidden_provider,
        )

    assert external.read_bytes() == b"unchanged"


@pytest.mark.parametrize(
    "simulate",
    [False, None, 1, "yes"],
)
def test_production_check_blocked(
    control, installed, simulate
):
    with pytest.raises(UpdateCheckError):
        run_persistent_check(
            control,
            installed,
            trigger="manual",
            now=100000,
            simulated_provider=forbidden_provider,
            simulate=simulate,
        )

    assert not tuple(control.iterdir())


@pytest.mark.parametrize(
    "attempt,success",
    [
        (None, 100),
        (100, 101),
        (-1, None),
        (True, None),
        (100, "99"),
    ],
)
def test_invalid_restored_history(
    attempt, success
):
    with pytest.raises(UpdateCheckError):
        UpdateCheckController(
            last_attempt=attempt,
            last_success=success,
        )


def test_valid_restored_history():
    controller = UpdateCheckController(
        last_attempt=100,
        last_success=99,
    )

    assert controller.last_attempt == 100
    assert controller.last_success == 99


def test_storage_failure_not_reported_as_success(
    control, installed, available, monkeypatch
):
    from updater import persistent_check

    def fail_write(*args, **kwargs):
        raise OSError("Simulated storage failure")

    monkeypatch.setattr(
        persistent_check,
        "write_check_state",
        fail_write,
    )

    with pytest.raises(
        OSError,
        match="Simulated storage failure",
    ):
        run(
            control,
            installed,
            lambda: available,
        )

    assert read_check_state(control) is None
