"""Update marker backup exclusion and recovery diagnostics."""

import errno
import os

import pytest

from app.core.instance_lock import runtime_instance_lock
from app.core.runtime_recovery import inspect_runtime_recovery

from app.core.runtime_state import (
    STATE_FILE,
    ACTIVE,
    CLEAN,
)

from app.core.restore_guard import (
    RESTORE_JOURNAL,
    RESTORE_RELEASE_PENDING,
)

from app.core.update_guard import UPDATE_PENDING

from installer.backup_inventory import RUNTIME_CONTROL_FILES


@pytest.fixture
def runtime(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)

    with runtime_instance_lock(root):
        pass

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
        path = runtime / STATE_FILE
        path.write_bytes(state)
        path.chmod(0o600)


def test_backup_control_exclusion():
    assert UPDATE_PENDING in RUNTIME_CONTROL_FILES
    assert RESTORE_JOURNAL in RUNTIME_CONTROL_FILES
    assert RESTORE_RELEASE_PENDING in RUNTIME_CONTROL_FILES
    assert STATE_FILE in RUNTIME_CONTROL_FILES

    for name in (
        "settings.json",
        "oscam.conf",
        "oscam.server",
        "oscam.user",
    ):
        assert name not in RUNTIME_CONTROL_FILES


@pytest.mark.parametrize(
    "state,reason",
    [
        (None, "first_start"),
        (CLEAN, "clean_shutdown"),
    ],
)
def test_clear_runtime(runtime, state, reason):
    set_state(runtime, state)

    before = snapshot(runtime)

    report = inspect_runtime_recovery(runtime)

    assert report.status == "ready"
    assert report.startup_allowed is True
    assert report.recovery_required is False
    assert report.reason == reason

    assert snapshot(runtime) == before


@pytest.mark.parametrize(
    "state",
    [None, CLEAN, ACTIVE, b"invalid"],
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
def test_update_recovery_diagnostics(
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

    report = inspect_runtime_recovery(runtime)

    assert report.status == "recovery_required"
    assert report.startup_allowed is False
    assert report.recovery_required is True
    assert report.reason == "interrupted_update"

    assert snapshot(runtime) == before
    assert os.path.lexists(marker)
    assert settings.read_bytes() == b'{"preserved":true}'


@pytest.mark.parametrize(
    "restore_marker",
    [RESTORE_JOURNAL, RESTORE_RELEASE_PENDING],
)
@pytest.mark.parametrize(
    "with_update", [False, True]
)
def test_restore_recovery_priority(
    runtime, restore_marker, with_update
):
    (runtime / restore_marker).write_bytes(
        b"pending restore"
    )

    if with_update:
        (runtime / UPDATE_PENDING).write_bytes(
            b"pending update"
        )

    before = snapshot(runtime)

    report = inspect_runtime_recovery(runtime)

    assert report.status == "recovery_required"
    assert report.startup_allowed is False
    assert report.recovery_required is True
    assert report.reason == "interrupted_restore"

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

        report = inspect_runtime_recovery(runtime)

        assert report.status == "recovery_required"
        assert report.startup_allowed is False
        assert report.recovery_required is True
        assert report.reason == "interrupted_update"

    assert snapshot(runtime) == before


def test_busy_runtime_priority(runtime):
    marker = runtime / UPDATE_PENDING
    marker.write_bytes(b"pending update")

    before = snapshot(runtime)

    with runtime_instance_lock(runtime):
        report = inspect_runtime_recovery(runtime)

        assert report.status == "busy"
        assert report.startup_allowed is False

    assert snapshot(runtime) == before


def test_unclean_runtime_without_marker(runtime):
    set_state(runtime, ACTIVE)

    report = inspect_runtime_recovery(runtime)

    assert report.status == "recovery_required"
    assert report.startup_allowed is False
    assert report.recovery_required is True
    assert report.reason == "unclean_runtime_shutdown"


def test_repeated_diagnostics_preserve_marker(runtime):
    marker = runtime / UPDATE_PENDING
    marker.write_bytes(b"pending update")

    before = snapshot(runtime)

    for _ in range(5):
        report = inspect_runtime_recovery(runtime)

        assert report.status == "recovery_required"
        assert report.startup_allowed is False
        assert report.reason == "interrupted_update"

    assert snapshot(runtime) == before
    assert marker.read_bytes() == b"pending update"
