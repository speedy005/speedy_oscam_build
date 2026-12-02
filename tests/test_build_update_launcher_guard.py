"""Installer and managed launcher update barrier tests."""

import errno
import os

import pytest

from app.core.update_guard import UPDATE_PENDING, UpdateRecoveryRequired
from app.core.instance_lock import LOCK_FILENAME
import app.core.installation_layout as installation_layout

from installer.installation_startup_guard import (
    inspect_startup_permission,
    require_installation_startup,
    InstallationStartupRefused,
)

from installer.managed_launcher import (
    inspect_managed_launcher,
    require_managed_startup,
    ManagedLauncherError,
    EXIT_CODES,
)


@pytest.fixture
def layout(tmp_path):
    manager = tmp_path / "patch-manager"
    runtime = tmp_path / "runtime"
    home = tmp_path / "home"

    manager.mkdir(mode=0o700)
    runtime.mkdir(mode=0o700)
    home.mkdir(mode=0o700)

    return manager, runtime, home


def arguments(layout):
    manager, runtime, home = layout

    return {
        "patch_manager_root": manager,
        "runtime_root": runtime,
        "home": home,
    }


def inspect(layout):
    return inspect_startup_permission(
        **arguments(layout)
    )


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


def test_no_marker_preserves_installation_status(layout):
    _, runtime, _ = layout

    decision = inspect(layout)

    assert decision.status == "not_installed"
    assert decision.startup_authorized is False
    assert decision.production_authorized is False
    assert not list(runtime.iterdir())


def test_missing_runtime_not_created(layout):
    _, runtime, _ = layout
    runtime.rmdir()

    decision = inspect(layout)

    assert decision.status == "not_installed"
    assert not runtime.exists()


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
def test_update_marker_blocks_installer_and_launcher(
    layout, kind, monkeypatch
):
    manager, runtime, home = layout
    monkeypatch.setattr(
        installation_layout,
        '_trusted_production_home',
        lambda: home,
    )
    (runtime / LOCK_FILENAME).touch(mode=0o600)
    marker = runtime / UPDATE_PENDING

    if kind == "directory":
        marker.mkdir()

    elif kind == "symlink":
        target = runtime / "target"
        target.write_bytes(b"test")
        marker.symlink_to(target)

    elif kind == "dangling_symlink":
        marker.symlink_to(runtime / "missing")

    elif kind == "hardlink":
        target = runtime / "target"
        target.write_bytes(b"test")
        marker.hardlink_to(target)

    elif kind == "fifo":
        os.mkfifo(marker, 0o600)

    elif kind == "unreadable":
        marker.write_bytes(b"pending")
        marker.chmod(0)

    else:
        marker.write_bytes(
            b"" if kind == "empty" else b"pending"
        )

    before = tuple(
        snapshot(root)
        for root in (manager, runtime, home)
    )

    decision = inspect(layout)

    assert decision.status == "blocked"
    assert decision.reason == "update_recovery_required"
    assert decision.startup_authorized is False
    assert decision.production_authorized is False

    launcher = inspect_managed_launcher(
        **arguments(layout)
    )

    assert launcher.status == "blocked"
    assert launcher.reason == "update_recovery_required"
    assert launcher.action == "blocked"
    assert EXIT_CODES[launcher.status] == 13

    for field in (
        "startup_authorized",
        "production_authorized",
        "startup_performed",
        "installation_performed",
        "network_performed",
    ):
        assert getattr(launcher, field) is False

    with pytest.raises(
        InstallationStartupRefused,
        match="update_recovery_required",
    ):
        require_installation_startup(
            **arguments(layout)
        )

    with pytest.raises(
        ManagedLauncherError,
        match="Managed production startup blocked:",
    ) as blocked:
        require_managed_startup(
            **arguments(layout)
        )

    assert isinstance(
        blocked.value.__cause__, UpdateRecoveryRequired
    )
    assert str(blocked.value.__cause__) == (
        "Interrupted update requires recovery."
    )

    assert tuple(
        snapshot(root)
        for root in (manager, runtime, home)
    ) == before

    assert os.path.lexists(marker)


@pytest.mark.parametrize(
    "error_number",
    [errno.EIO, errno.EACCES, errno.EPERM],
)
def test_marker_stat_failure_blocks(
    layout, monkeypatch, error_number
):
    import app.core.update_guard as guard

    _, runtime, _ = layout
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

        decision = inspect(layout)

        assert decision.status == "blocked"
        assert decision.reason == "update_recovery_required"
        assert decision.startup_authorized is False

    assert snapshot(runtime) == before


def test_repeated_inspections_retain_marker(layout):
    _, runtime, _ = layout

    marker = runtime / UPDATE_PENDING
    marker.write_bytes(b"pending update")

    before = snapshot(runtime)

    for _ in range(5):
        decision = inspect(layout)

        assert decision.status == "blocked"
        assert decision.reason == "update_recovery_required"

    assert snapshot(runtime) == before
    assert marker.read_bytes() == b"pending update"


def test_runtime_directory_symlink_blocks(layout):
    _, runtime, _ = layout

    runtime.rmdir()

    target = runtime.parent / "foreign-runtime"
    target.mkdir(mode=0o700)
    runtime.symlink_to(target)

    decision = inspect(layout)

    assert decision.status == "blocked"
    assert decision.startup_authorized is False
    assert not list(target.iterdir())


def test_runtime_regular_file_blocks(layout):
    _, runtime, _ = layout

    runtime.rmdir()
    runtime.write_bytes(b"not a directory")

    decision = inspect(layout)

    assert decision.status == "blocked"
    assert decision.startup_authorized is False
    assert runtime.read_bytes() == b"not a directory"
