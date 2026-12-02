"""Restore journal and fail-closed startup regression."""

from dataclasses import replace
import os

import pytest

from app.core.restore_guard import (
    RESTORE_JOURNAL,
    RestoreRecoveryRequired,
    require_restore_clear,
)

from app.core.instance_lock import runtime_instance_lock

from installer.restore_journal import (
    RestoreJournalError,
    create_restore_journal,
    advance_restore_journal,
    inspect_restore_journal,
    encode_restore_journal,
    decode_restore_journal,
)


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "runtime"
    path.mkdir(mode=0o700)
    return path


def create(root):
    return create_restore_journal(
        root, "a" * 64, "b" * 64
    )


def test_missing(root):
    assert inspect_restore_journal(root) is None


def test_create(root):
    journal = create(root)

    assert journal.state == "prepared"
    assert journal.revision == 0
    assert inspect_restore_journal(root) == journal


def test_roundtrip(root):
    journal = create(root)

    assert decode_restore_journal(
        encode_restore_journal(journal)
    ) == journal


def test_private_permissions(root):
    create(root)

    assert (
        (root / RESTORE_JOURNAL).stat().st_mode
        & 0o777
    ) == 0o600


def test_no_overwrite(root):
    journal = create(root)

    with pytest.raises(RestoreJournalError):
        create(root)

    assert inspect_restore_journal(root) == journal


def test_commit_sequence(root):
    journal = create(root)

    for state in (
        "applying",
        "verifying",
        "committed",
    ):
        journal = advance_restore_journal(
            root, journal, state
        )

    assert journal.revision == 3
    assert inspect_restore_journal(root) == journal


@pytest.mark.parametrize("phase", [
    "prepared",
    "applying",
    "verifying",
])
def test_rollback_sequence(root, phase):
    journal = create(root)

    if phase in {"applying", "verifying"}:
        journal = advance_restore_journal(
            root, journal, "applying"
        )

    if phase == "verifying":
        journal = advance_restore_journal(
            root, journal, "verifying"
        )

    journal = advance_restore_journal(
        root, journal, "rolling_back"
    )

    journal = advance_restore_journal(
        root, journal, "rolled_back"
    )

    assert inspect_restore_journal(root) == journal


@pytest.mark.parametrize("target", [
    "committed",
    "rolled_back",
    "verifying",
    "prepared",
    "unknown",
    None,
])
def test_invalid_transition(root, target):
    journal = create(root)

    with pytest.raises(RestoreJournalError):
        advance_restore_journal(
            root, journal, target
        )

    assert inspect_restore_journal(root) == journal


def test_stale_revision(root):
    original = create(root)

    current = advance_restore_journal(
        root, original, "applying"
    )

    with pytest.raises(RestoreJournalError):
        advance_restore_journal(
            root, original, "rolling_back"
        )

    assert inspect_restore_journal(root) == current


@pytest.mark.parametrize("digest", [
    "",
    "x" * 64,
    "A" * 64,
    "a" * 63,
    None,
])
def test_invalid_digest(root, digest):
    with pytest.raises(RestoreJournalError):
        create_restore_journal(
            root, digest, "b" * 64
        )

    assert inspect_restore_journal(root) is None


@pytest.mark.parametrize("raw", [
    b"",
    b"{}",
    b"invalid",
    b"x" * 16385,
])
def test_invalid_encoding(raw):
    with pytest.raises(RestoreJournalError):
        decode_restore_journal(raw)


def test_modified_checksum(root):
    raw = encode_restore_journal(create(root))

    with pytest.raises(RestoreJournalError):
        decode_restore_journal(
            raw.replace(b"prepared", b"applying")
        )


def test_invalid_revision(root):
    journal = replace(create(root), revision=99)

    with pytest.raises(RestoreJournalError):
        encode_restore_journal(journal)


def test_guard_clear(root):
    descriptor = os.open(root, os.O_DIRECTORY)

    try:
        require_restore_clear(descriptor)
    finally:
        os.close(descriptor)


@pytest.mark.parametrize("kind", [
    "valid",
    "corrupt",
    "empty",
    "directory",
    "dangling_symlink",
    "fifo",
])
def test_guard_blocks_existing_journal(root, kind):
    path = root / RESTORE_JOURNAL

    if kind == "valid":
        create(root)

    elif kind == "corrupt":
        path.write_bytes(b"invalid")

    elif kind == "empty":
        path.touch()

    elif kind == "directory":
        path.mkdir()

    elif kind == "dangling_symlink":
        path.symlink_to("missing")

    elif kind == "fifo":
        os.mkfifo(path)

    descriptor = os.open(root, os.O_DIRECTORY)

    try:
        with pytest.raises(RestoreRecoveryRequired):
            require_restore_clear(descriptor)
    finally:
        os.close(descriptor)


def test_runtime_lock_preserved(root):
    with runtime_instance_lock(root):
        lock = root / ".speedy-build-station.lock"
        before = lock.stat()

        journal = create(root)

        advance_restore_journal(
            root, journal, "applying"
        )

        assert lock.stat().st_ino == before.st_ino
        assert lock.stat().st_dev == before.st_dev


def test_terminal_journal_remains_blocking(root):
    journal = create(root)

    for state in (
        "applying",
        "verifying",
        "committed",
    ):
        journal = advance_restore_journal(
            root, journal, state
        )

    descriptor = os.open(root, os.O_DIRECTORY)

    try:
        with pytest.raises(RestoreRecoveryRequired):
            require_restore_clear(descriptor)
    finally:
        os.close(descriptor)


def test_no_temporary_files(root):
    journal = create(root)

    advance_restore_journal(
        root, journal, "applying"
    )

    assert sorted(
        path.name for path in root.iterdir()
    ) == [RESTORE_JOURNAL]


def test_startup_integration(root):
    from app.core.runtime_state import begin_runtime

    create(root)

    with runtime_instance_lock(root):
        with pytest.raises(
            Exception,
            match="Interrupted restoration",
        ):
            begin_runtime(root)

    assert not (root / ".speedy-runtime-state").exists()


def test_maintenance_integration(root):
    from installer.maintenance_integration import (
        MaintenanceIntegrationError,
        verify_maintenance_runtime,
    )

    create(root)

    with pytest.raises(
        MaintenanceIntegrationError,
        match="Interrupted restoration",
    ):
        verify_maintenance_runtime(root)


def test_backup_excludes_journal(root):
    from installer.backup_inventory import (
        inspect_backup_inventory,
    )

    program = root.parent / "program"
    program.mkdir()

    create(root)

    result = inspect_backup_inventory(program, root)

    assert (
        "runtime/" + RESTORE_JOURNAL
    ) in result.excluded

    assert not result.entries
