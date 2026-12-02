"""Persistent update startup marker tests."""

from dataclasses import replace
from pathlib import Path
import errno
import os
import stat
import tempfile

import pytest

from app.core.update_guard import (
    UPDATE_PENDING,
    UpdateRecoveryRequired,
    require_update_clear,
)

from app.core.restore_guard import (
    RESTORE_JOURNAL,
    RESTORE_RELEASE_PENDING,
    RestoreRecoveryRequired,
    require_restore_clear,
)

from updater.update_recovery_journal import (
    encode_journal,
)

from updater.update_recovery_storage import (
    publish_recovery_journal,
    advance_recovery_journal,
    read_recovery_journal,
)

from updater.update_startup_marker import (
    UpdateStartupMarkerError,
    create_isolated_startup_marker,
    require_marker_release_authorization,
)

from tests.test_build_update_recovery_journal import (
    journal,
)


def check_clear(root):
    descriptor = os.open(
        root,
        os.O_RDONLY | os.O_DIRECTORY,
    )

    try:
        require_update_clear(descriptor)
    finally:
        os.close(descriptor)


def check_restore(root):
    descriptor = os.open(
        root,
        os.O_RDONLY | os.O_DIRECTORY,
    )

    try:
        require_restore_clear(descriptor)
    finally:
        os.close(descriptor)


@pytest.fixture
def sandbox(journal):
    with tempfile.TemporaryDirectory(
        prefix="speedy-update-marker-",
        dir="/tmp",
    ) as temporary:

        root = Path(temporary).resolve()

        publish_recovery_journal(
            root, journal, simulate=True
        )

        yield root, journal


def create(fixture):
    root, journal = fixture

    return create_isolated_startup_marker(
        root, journal, simulate=True
    )


def test_missing_marker(tmp_path):
    check_clear(tmp_path)

    assert not list(tmp_path.iterdir())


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
def test_every_marker_blocks(tmp_path, kind):
    path = tmp_path / UPDATE_PENDING

    if kind == "directory":
        path.mkdir()

    elif kind == "symlink":
        target = tmp_path / "target"
        target.write_bytes(b"test")
        path.symlink_to(target)

    elif kind == "dangling_symlink":
        path.symlink_to(tmp_path / "missing")

    elif kind == "hardlink":
        target = tmp_path / "target"
        target.write_bytes(b"test")
        path.hardlink_to(target)

    elif kind == "fifo":
        os.mkfifo(path, 0o600)

    elif kind == "unreadable":
        path.write_bytes(b"test")
        path.chmod(0)

    else:
        path.write_bytes(
            b"" if kind == "empty" else b"invalid"
        )

    with pytest.raises(UpdateRecoveryRequired):
        check_clear(tmp_path)

    assert os.path.lexists(path)


def test_stat_error_blocks(tmp_path, monkeypatch):
    import app.core.update_guard as guard

    descriptor = os.open(
        tmp_path, os.O_RDONLY | os.O_DIRECTORY
    )

    def fail(*args, **kwargs):
        raise OSError(errno.EIO, "Simulated stat failure")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(guard.os, "stat", fail)

            with pytest.raises(UpdateRecoveryRequired):
                require_update_clear(descriptor)
    finally:
        os.close(descriptor)


def test_marker_publication(sandbox):
    root, journal = sandbox

    result = create(sandbox)
    path = root / UPDATE_PENDING

    assert path.read_bytes() == encode_journal(journal)
    assert result.marker_path == path
    assert result.transaction_id == journal.transaction_id
    assert result.isolated_marker_created is True

    info = path.lstat()

    assert stat.S_IMODE(info.st_mode) == 0o600
    assert info.st_uid == os.geteuid()
    assert info.st_nlink == 1

    for field in (
        "production_marker_created",
        "runtime_reserved",
        "startup_authorized",
        "recovery_authorized",
        "production_authorized",
    ):
        assert getattr(result, field) is False

    with pytest.raises(UpdateRecoveryRequired):
        check_clear(root)


def test_marker_not_overwritten(sandbox):
    root, _ = sandbox

    create(sandbox)

    path = root / UPDATE_PENDING
    before = path.stat()
    raw = path.read_bytes()

    with pytest.raises(UpdateStartupMarkerError):
        create(sandbox)

    assert path.read_bytes() == raw
    assert path.stat().st_ino == before.st_ino
    assert path.stat().st_mtime_ns == before.st_mtime_ns


def test_missing_journal(journal):
    with tempfile.TemporaryDirectory(
        prefix="speedy-update-marker-",
        dir="/tmp",
    ) as temporary:

        root = Path(temporary).resolve()

        with pytest.raises(UpdateStartupMarkerError):
            create((root, journal))

        assert not (root / UPDATE_PENDING).exists()


def test_foreign_journal(sandbox):
    root, journal = sandbox

    foreign = replace(
        journal,
        transaction_id="e" * 32,
    )

    with pytest.raises(UpdateStartupMarkerError):
        create((root, foreign))

    assert not (root / UPDATE_PENDING).exists()


def test_noninitial_journal(sandbox):
    root, journal = sandbox

    current = advance_recovery_journal(
        root, journal,
        "startup_blocked",
        simulate=True,
    )

    with pytest.raises(UpdateStartupMarkerError):
        create((root, current))

    assert not (root / UPDATE_PENDING).exists()


def test_non_sandbox_rejected(tmp_path, journal):
    with pytest.raises(UpdateStartupMarkerError):
        create((tmp_path, journal))

    assert not list(tmp_path.iterdir())


def test_unsafe_sandbox_permissions(sandbox):
    root, _ = sandbox
    root.chmod(0o755)

    with pytest.raises(UpdateStartupMarkerError):
        create(sandbox)

    assert not (root / UPDATE_PENDING).exists()


@pytest.mark.parametrize("simulate", [False, None, 1])
def test_explicit_simulation(sandbox, simulate):
    root, journal = sandbox

    with pytest.raises(UpdateStartupMarkerError):
        create_isolated_startup_marker(
            root, journal, simulate=simulate
        )

    assert not (root / UPDATE_PENDING).exists()


@pytest.mark.parametrize(
    "error_number",
    [errno.EIO, errno.ENOSPC, errno.EACCES],
)
def test_failed_write_retains_marker(
    sandbox, monkeypatch, error_number
):
    import updater.update_startup_marker as marker

    root, journal = sandbox

    def fail(*args):
        raise OSError(
            error_number,
            "Simulated marker write failure",
        )

    with monkeypatch.context() as patch:
        patch.setattr(marker.os, "write", fail)

        with pytest.raises(UpdateStartupMarkerError):
            create(sandbox)

    assert (root / UPDATE_PENDING).exists()
    assert read_recovery_journal(root) == journal

    with pytest.raises(UpdateRecoveryRequired):
        check_clear(root)


@pytest.mark.parametrize(
    "kind", ["file", "directory"]
)
def test_fsync_failure_retains_marker(
    sandbox, monkeypatch, kind
):
    import updater.update_startup_marker as marker

    root, _ = sandbox
    real_fsync = marker.os.fsync

    def fail(descriptor):
        mode = os.fstat(descriptor).st_mode

        if (
            kind == "file" and stat.S_ISREG(mode)
            or kind == "directory" and stat.S_ISDIR(mode)
        ):
            raise OSError(
                errno.EIO,
                "Simulated marker synchronization failure",
            )

        return real_fsync(descriptor)

    with monkeypatch.context() as patch:
        patch.setattr(marker.os, "fsync", fail)

        with pytest.raises(UpdateStartupMarkerError):
            create(sandbox)

    assert (root / UPDATE_PENDING).exists()

    with pytest.raises(UpdateRecoveryRequired):
        check_clear(root)


def test_completed_simulation_does_not_release_marker(
    sandbox
):
    root, journal = sandbox

    create(sandbox)

    current = journal

    for state in (
        "startup_blocked",
        "exchange_started",
        "exchange_verified",
        "completed",
    ):
        current = advance_recovery_journal(
            root, current, state,
            simulate=True,
        )

    assert current.state == "completed"

    with pytest.raises(UpdateRecoveryRequired):
        check_clear(root)


@pytest.mark.parametrize(
    "restore_marker",
    [RESTORE_JOURNAL, RESTORE_RELEASE_PENDING],
)
def test_independent_restore_guard(
    tmp_path, restore_marker
):
    path = tmp_path / restore_marker
    path.write_bytes(b"restore pending")

    check_clear(tmp_path)

    with pytest.raises(RestoreRecoveryRequired):
        check_restore(tmp_path)

    (tmp_path / UPDATE_PENDING).write_bytes(
        b"update pending"
    )

    with pytest.raises(UpdateRecoveryRequired):
        check_clear(tmp_path)

    with pytest.raises(RestoreRecoveryRequired):
        check_restore(tmp_path)

    assert path.read_bytes() == b"restore pending"


def test_release_authorization_blocked(sandbox):
    root, _ = sandbox

    evidence = create(sandbox)

    with pytest.raises(UpdateStartupMarkerError):
        require_marker_release_authorization(evidence)

    with pytest.raises(UpdateRecoveryRequired):
        check_clear(root)
