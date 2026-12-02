"""Atomic recovery journal storage and fault injection tests."""

from dataclasses import replace
import errno
import os
import stat

import pytest

import updater.update_recovery_storage as storage

from installer.installation_session import (
    _session_lock,
)

from updater.update_recovery_journal import (
    JOURNAL_NAME,
    MAX_JOURNAL_BYTES,
    encode_journal,
    transition_journal,
)

from updater.update_recovery_storage import (
    UpdateRecoveryStorageError,
    read_recovery_journal,
    publish_recovery_journal,
    advance_recovery_journal,
    require_persistent_recovery_execution,
)

from tests.test_build_update_recovery_journal import (
    journal,
)


@pytest.fixture
def control(tmp_path):
    root = tmp_path / "recovery-control"
    root.mkdir(mode=0o700)
    return root


@pytest.fixture
def stored(control, journal):
    publish_recovery_journal(
        control, journal, simulate=True
    )

    return control, journal


def pending(root):
    return list(
        root.glob(".update-recovery-pending-*")
    )


def test_missing_read_is_read_only(control):
    assert read_recovery_journal(control) is None
    assert not list(control.iterdir())


def test_initial_publication(control, journal):
    result = publish_recovery_journal(
        control, journal, simulate=True
    )

    path = control / JOURNAL_NAME

    assert result == journal
    assert path.read_bytes() == encode_journal(journal)
    assert read_recovery_journal(control) == journal

    info = path.lstat()

    assert stat.S_IMODE(info.st_mode) == 0o600
    assert info.st_uid == os.geteuid()
    assert info.st_nlink == 1
    assert not pending(control)


def test_read_does_not_modify_journal(stored):
    control, journal = stored
    path = control / JOURNAL_NAME

    before = path.stat()
    content = path.read_bytes()

    assert read_recovery_journal(control) == journal

    after = path.stat()

    assert path.read_bytes() == content
    assert after.st_ino == before.st_ino
    assert after.st_mtime_ns == before.st_mtime_ns
    assert after.st_ctime_ns == before.st_ctime_ns


def test_no_overwrite(stored):
    control, journal = stored

    path = control / JOURNAL_NAME
    before = path.stat()

    with pytest.raises(UpdateRecoveryStorageError):
        publish_recovery_journal(
            control, journal, simulate=True
        )

    assert path.stat().st_ino == before.st_ino
    assert read_recovery_journal(control) == journal
    assert not pending(control)


def test_noninitial_publication(control, journal):
    updated = transition_journal(
        journal, "startup_blocked", simulate=True
    )

    with pytest.raises(UpdateRecoveryStorageError):
        publish_recovery_journal(
            control, updated, simulate=True
        )

    assert not list(control.iterdir())


@pytest.mark.parametrize(
    "states",
    [
        (
            "startup_blocked",
            "exchange_started",
            "exchange_verified",
            "completed",
        ),
        (
            "startup_blocked",
            "exchange_started",
            "recovery_required",
            "rollback_started",
            "rollback_verified",
            "rolled_back",
        ),
        ("aborted",),
        (
            "startup_blocked",
            "recovery_required",
            "rollback_started",
            "recovery_required",
            "rollback_started",
            "rollback_verified",
            "rolled_back",
        ),
    ],
)
def test_persistent_state_history(stored, states):
    control, current = stored

    for revision, state in enumerate(states, start=1):
        current = advance_recovery_journal(
            control,
            current,
            state,
            simulate=True,
        )

        assert current.revision == revision
        assert current.state == state

        # Reload persistent state after every transition.
        assert read_recovery_journal(control) == current

        assert current.production_authorized is False
        assert current.exchange_performed is False
        assert current.rollback_performed is False
        assert not pending(control)


def test_stale_writer_rejected(stored):
    control, original = stored

    current = advance_recovery_journal(
        control,
        original,
        "startup_blocked",
        simulate=True,
    )

    with pytest.raises(UpdateRecoveryStorageError):
        advance_recovery_journal(
            control,
            original,
            "aborted",
            simulate=True,
        )

    assert read_recovery_journal(control) == current


def test_foreign_transaction_rejected(stored):
    control, original = stored

    foreign = replace(
        original,
        transaction_id="e" * 32,
    )

    with pytest.raises(UpdateRecoveryStorageError):
        advance_recovery_journal(
            control,
            foreign,
            "startup_blocked",
            simulate=True,
        )

    assert read_recovery_journal(control) == original


def test_illegal_transition_rejected(stored):
    control, original = stored

    with pytest.raises(UpdateRecoveryStorageError):
        advance_recovery_journal(
            control,
            original,
            "completed",
            simulate=True,
        )

    assert read_recovery_journal(control) == original


def test_missing_previous_journal(control, journal):
    with pytest.raises(UpdateRecoveryStorageError):
        advance_recovery_journal(
            control,
            journal,
            "startup_blocked",
            simulate=True,
        )

    assert read_recovery_journal(control) is None


@pytest.mark.parametrize("simulate", [False, None, 1])
def test_publication_requires_simulation(
    control, journal, simulate
):
    with pytest.raises(UpdateRecoveryStorageError):
        publish_recovery_journal(
            control, journal, simulate=simulate
        )

    assert not list(control.iterdir())


@pytest.mark.parametrize("simulate", [False, None, 1])
def test_transition_requires_simulation(stored, simulate):
    control, original = stored

    with pytest.raises(UpdateRecoveryStorageError):
        advance_recovery_journal(
            control,
            original,
            "startup_blocked",
            simulate=simulate,
        )

    assert read_recovery_journal(control) == original


@pytest.mark.parametrize(
    "damage",
    [
        "corrupt",
        "empty",
        "oversized",
        "symlink",
        "dangling_symlink",
        "hardlink",
        "directory",
        "fifo",
        "mode",
    ],
)
def test_unsafe_journal_rejected(stored, damage):
    control, original = stored
    path = control / JOURNAL_NAME

    if damage == "corrupt":
        path.write_bytes(b"invalid")

    elif damage == "empty":
        path.write_bytes(b"")

    elif damage == "oversized":
        path.write_bytes(
            b"x" * (MAX_JOURNAL_BYTES + 1)
        )

    elif damage == "symlink":
        target = control / "original"
        path.rename(target)
        path.symlink_to(target)

    elif damage == "dangling_symlink":
        path.unlink()
        path.symlink_to(control / "missing")

    elif damage == "hardlink":
        (control / "alias").hardlink_to(path)

    elif damage == "directory":
        path.unlink()
        path.mkdir()

    elif damage == "fifo":
        path.unlink()
        os.mkfifo(path, 0o600)

    else:
        path.chmod(0o644)

    with pytest.raises(UpdateRecoveryStorageError):
        read_recovery_journal(control)

    with pytest.raises(UpdateRecoveryStorageError):
        advance_recovery_journal(
            control,
            original,
            "startup_blocked",
            simulate=True,
        )

    assert not pending(control)


def test_unsafe_control_permissions(stored):
    control, _ = stored
    control.chmod(0o755)

    with pytest.raises(UpdateRecoveryStorageError):
        read_recovery_journal(control)


def test_symlink_control_root(stored, tmp_path):
    control, _ = stored

    alias = tmp_path / "alias-control"
    alias.symlink_to(control, target_is_directory=True)

    with pytest.raises(UpdateRecoveryStorageError):
        read_recovery_journal(alias)


def test_missing_control_root(tmp_path):
    root = tmp_path / "missing-control"

    with pytest.raises(UpdateRecoveryStorageError):
        read_recovery_journal(root)

    assert not root.exists()


def test_active_session_blocks_publication(control, journal):
    with _session_lock(control):
        with pytest.raises(UpdateRecoveryStorageError):
            publish_recovery_journal(
                control, journal, simulate=True
            )

    assert read_recovery_journal(control) is None


def test_active_session_blocks_transition(stored):
    control, original = stored

    with _session_lock(control):
        with pytest.raises(UpdateRecoveryStorageError):
            advance_recovery_journal(
                control,
                original,
                "startup_blocked",
                simulate=True,
            )

    assert read_recovery_journal(control) == original


@pytest.mark.parametrize(
    "error_number",
    [errno.ENOSPC, errno.EIO, errno.EACCES],
)
def test_write_failure_preserves_previous(
    stored, monkeypatch, error_number
):
    control, original = stored

    def fail(descriptor, content):
        raise OSError(
            error_number, "Simulated write failure"
        )

    with monkeypatch.context() as patch:
        patch.setattr(storage.os, "write", fail)

        with pytest.raises(UpdateRecoveryStorageError):
            advance_recovery_journal(
                control,
                original,
                "startup_blocked",
                simulate=True,
            )

    assert read_recovery_journal(control) == original
    assert not pending(control)


def test_short_writes(stored, monkeypatch):
    control, original = stored

    real_write = storage.os.write

    def short_write(descriptor, content):
        return real_write(descriptor, content[:7])

    with monkeypatch.context() as patch:
        patch.setattr(
            storage.os, "write", short_write
        )

        updated = advance_recovery_journal(
            control,
            original,
            "startup_blocked",
            simulate=True,
        )

    assert read_recovery_journal(control) == updated
    assert not pending(control)


def test_zero_write(stored, monkeypatch):
    control, original = stored

    with monkeypatch.context() as patch:
        patch.setattr(
            storage.os,
            "write",
            lambda *args: 0,
        )

        with pytest.raises(UpdateRecoveryStorageError):
            advance_recovery_journal(
                control,
                original,
                "startup_blocked",
                simulate=True,
            )

    assert read_recovery_journal(control) == original
    assert not pending(control)


def test_file_fsync_failure(stored, monkeypatch):
    control, original = stored

    real_fsync = storage.os.fsync

    def fail(descriptor):
        if stat.S_ISREG(
            os.fstat(descriptor).st_mode
        ):
            raise OSError(
                errno.EIO,
                "Simulated file synchronization failure",
            )

        return real_fsync(descriptor)

    with monkeypatch.context() as patch:
        patch.setattr(storage.os, "fsync", fail)

        with pytest.raises(UpdateRecoveryStorageError):
            advance_recovery_journal(
                control,
                original,
                "startup_blocked",
                simulate=True,
            )

    assert read_recovery_journal(control) == original
    assert not pending(control)


def test_replace_failure(stored, monkeypatch):
    control, original = stored

    def fail(*args, **kwargs):
        raise OSError(
            errno.EIO, "Simulated replacement failure"
        )

    with monkeypatch.context() as patch:
        patch.setattr(storage.os, "replace", fail)

        with pytest.raises(UpdateRecoveryStorageError):
            advance_recovery_journal(
                control,
                original,
                "startup_blocked",
                simulate=True,
            )

    assert read_recovery_journal(control) == original
    assert not pending(control)


def test_initial_link_failure(
    control, journal, monkeypatch
):
    def fail(*args, **kwargs):
        raise OSError(
            errno.EIO, "Simulated publication failure"
        )

    with monkeypatch.context() as patch:
        patch.setattr(storage.os, "link", fail)

        with pytest.raises(UpdateRecoveryStorageError):
            publish_recovery_journal(
                control, journal, simulate=True
            )

    assert read_recovery_journal(control) is None
    assert not pending(control)


def test_directory_fsync_failure_after_replace(
    stored, monkeypatch
):
    control, original = stored

    real_fsync = storage.os.fsync

    def fail(descriptor):
        if stat.S_ISDIR(
            os.fstat(descriptor).st_mode
        ):
            raise OSError(
                errno.EIO,
                "Simulated directory synchronization failure",
            )

        return real_fsync(descriptor)

    with monkeypatch.context() as patch:
        patch.setattr(storage.os, "fsync", fail)

        with pytest.raises(UpdateRecoveryStorageError):
            advance_recovery_journal(
                control,
                original,
                "startup_blocked",
                simulate=True,
            )

    # Replacement already occurred. Never report success,
    # but also never blindly overwrite the new state.
    current = read_recovery_journal(control)

    assert current.state == "startup_blocked"
    assert current.revision == 1
    assert current.production_authorized is False
    assert not pending(control)

    with pytest.raises(UpdateRecoveryStorageError):
        advance_recovery_journal(
            control,
            original,
            "aborted",
            simulate=True,
        )


def test_retry_after_prepublication_failure(
    stored, monkeypatch
):
    control, original = stored

    def fail(*args, **kwargs):
        raise OSError(
            errno.EIO, "Simulated replacement failure"
        )

    with monkeypatch.context() as patch:
        patch.setattr(storage.os, "replace", fail)

        with pytest.raises(UpdateRecoveryStorageError):
            advance_recovery_journal(
                control,
                original,
                "startup_blocked",
                simulate=True,
            )

    updated = advance_recovery_journal(
        control,
        original,
        "startup_blocked",
        simulate=True,
    )

    assert read_recovery_journal(control) == updated


def test_production_execution_blocked(stored):
    control, original = stored

    with pytest.raises(UpdateRecoveryStorageError):
        require_persistent_recovery_execution(
            read_recovery_journal(control)
        )

    assert read_recovery_journal(control) == original
