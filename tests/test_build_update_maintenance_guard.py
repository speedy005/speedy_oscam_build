"""Update recovery barrier for regular maintenance."""

import errno
import os

import pytest

from app.core.update_guard import (
    UPDATE_PENDING,
    UpdateRecoveryRequired,
)

from app.core.restore_guard import (
    RESTORE_JOURNAL,
    RESTORE_RELEASE_PENDING,
    RestoreRecoveryRequired,
)

from installer.maintenance_integration import (
    MaintenanceIntegrationError,
    RUNTIME_STATE_NAME,
    verify_maintenance_runtime,
)


@pytest.fixture
def runtime(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)

    return root


def snapshot(root):
    result = {}

    for path in root.iterdir():
        info = path.lstat()

        result[path.name] = (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    return result


def set_state(runtime, state):
    if state is not None:
        path = runtime / RUNTIME_STATE_NAME
        path.write_bytes(state)
        path.chmod(0o600)


@pytest.mark.parametrize(
    "state,expected",
    [
        (None, "uninitialized"),
        (b"clean-v1", "clean"),
        (b"clean-v1\n", "clean"),
    ],
)
def test_clear_runtime(runtime, state, expected):
    set_state(runtime, state)

    before = snapshot(runtime)

    assert verify_maintenance_runtime(runtime) == expected
    assert snapshot(runtime) == before


@pytest.mark.parametrize(
    "state",
    [
        None,
        b"clean-v1",
        b"active-v1",
        b"invalid",
    ],
)
@pytest.mark.parametrize(
    "kind",
    [
        "empty",
        "invalid",
        "regular",
        "directory",
        "symlink",
        "dangling_symlink",
        "hardlink",
        "fifo",
        "unreadable",
    ],
)
def test_update_marker_blocks_maintenance(
    runtime, state, kind
):
    set_state(runtime, state)

    settings = runtime / "settings.json"
    settings.write_bytes(b'{"preserved":true}')

    marker = runtime / UPDATE_PENDING

    if kind == "directory":
        marker.mkdir()

    elif kind == "symlink":
        marker.symlink_to(settings)

    elif kind == "dangling_symlink":
        marker.symlink_to(runtime / "missing")

    elif kind == "hardlink":
        marker.hardlink_to(settings)

    elif kind == "fifo":
        os.mkfifo(marker, 0o600)

    elif kind == "unreadable":
        marker.write_bytes(b"pending")
        marker.chmod(0)

    else:
        marker.write_bytes(
            b"" if kind == "empty"
            else b"invalid" if kind == "invalid"
            else b"pending update"
        )

    before = snapshot(runtime)

    with pytest.raises(
        MaintenanceIntegrationError,
        match="Interrupted update",
    ) as caught:
        verify_maintenance_runtime(runtime)

    assert isinstance(
        caught.value.__cause__,
        UpdateRecoveryRequired,
    )

    assert snapshot(runtime) == before
    assert os.path.lexists(marker)
    assert settings.read_bytes() == b'{"preserved":true}'

    state_path = runtime / RUNTIME_STATE_NAME

    if state is None:
        assert not state_path.exists()
    else:
        assert state_path.read_bytes() == state


@pytest.mark.parametrize(
    "restore_marker",
    [RESTORE_JOURNAL, RESTORE_RELEASE_PENDING],
)
@pytest.mark.parametrize(
    "with_update", [False, True]
)
def test_restore_priority(
    runtime, restore_marker, with_update
):
    (runtime / restore_marker).write_bytes(
        b"restore pending"
    )

    if with_update:
        (runtime / UPDATE_PENDING).write_bytes(
            b"update pending"
        )

    before = snapshot(runtime)

    with pytest.raises(
        MaintenanceIntegrationError,
        match="Interrupted restoration",
    ) as caught:
        verify_maintenance_runtime(runtime)

    assert isinstance(
        caught.value.__cause__,
        RestoreRecoveryRequired,
    )

    assert snapshot(runtime) == before


@pytest.mark.parametrize(
    "error_number",
    [errno.EIO, errno.EACCES, errno.EPERM],
)
def test_marker_access_failure(
    runtime, monkeypatch, error_number
):
    import app.core.update_guard as guard

    original = guard.os.stat

    def fail(path, *args, **kwargs):
        if path == UPDATE_PENDING:
            raise OSError(
                error_number,
                "Simulated marker access failure",
            )

        return original(path, *args, **kwargs)

    before = snapshot(runtime)

    with monkeypatch.context() as patch:
        patch.setattr(guard.os, "stat", fail)

        with pytest.raises(
            MaintenanceIntegrationError,
            match="Interrupted update",
        ):
            verify_maintenance_runtime(runtime)

    assert snapshot(runtime) == before


@pytest.mark.parametrize(
    "state",
    [b"active-v1", b"invalid"],
)
def test_existing_runtime_rejection(runtime, state):
    set_state(runtime, state)

    before = snapshot(runtime)

    with pytest.raises(MaintenanceIntegrationError):
        verify_maintenance_runtime(runtime)

    assert snapshot(runtime) == before


def test_repeated_maintenance_attempts(runtime):
    marker = runtime / UPDATE_PENDING
    marker.write_bytes(b"pending update")

    before = snapshot(runtime)

    for _ in range(5):
        with pytest.raises(
            MaintenanceIntegrationError,
            match="Interrupted update",
        ):
            verify_maintenance_runtime(runtime)

    assert snapshot(runtime) == before
    assert marker.read_bytes() == b"pending update"
