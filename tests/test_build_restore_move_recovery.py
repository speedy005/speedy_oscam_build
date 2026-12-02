"""Interrupted restore move diagnosis regression."""

import os
import stat

import pytest

from installer.restore_move_ledger import (
    RestoreMoveLedger,
    LEDGER_NAME,
)

from installer.restore_move_recovery import (
    diagnose_restore_moves,
    RestoreMoveRecoveryError,
)


@pytest.fixture
def environment(tmp_path):
    roots = tuple(
        tmp_path / name
        for name in (
            "target",
            "incoming",
            "rollback",
            "control",
        )
    )

    for root in roots:
        root.mkdir(mode=0o700)

    return roots


def diagnose(environment):
    target, incoming, rollback, control = environment

    return diagnose_restore_moves(
        control, target, incoming, rollback
    )


def identity(path):
    info = path.lstat()

    return (
        info.st_dev,
        info.st_ino,
        stat.S_IFMT(info.st_mode),
    )


def prepare(environment):
    target, incoming, rollback, control = environment

    source = incoming / "file"
    destination = target / "file"

    source.write_bytes(b"restored")

    expected = identity(source)

    ledger = RestoreMoveLedger(control)

    ledger.append(
        "forward_intent",
        source,
        destination,
        expected,
    )

    return ledger, source, destination, expected


def test_empty_ledger(environment):
    RestoreMoveLedger(environment[3])

    result = diagnose(environment)

    assert result.status == "no_pending_moves"
    assert result.recovery_required is False


@pytest.mark.parametrize("applied", [False, True])
def test_interrupted_forward(environment, applied):
    ledger, source, destination, expected = prepare(
        environment
    )

    if applied:
        os.rename(source, destination)

    result = diagnose(environment)

    assert result.status == (
        "forward_applied"
        if applied else "forward_not_applied"
    )

    assert result.recovery_required is True
    assert result.source_present is not applied
    assert result.destination_present is applied


def test_completed_forward(environment):
    ledger, source, destination, expected = prepare(
        environment
    )

    os.rename(source, destination)

    ledger.append(
        "forward_done",
        source,
        destination,
        expected,
    )

    result = diagnose(environment)

    assert result.status == "rollback_required"
    assert result.completed_moves == 1


@pytest.mark.parametrize("applied", [False, True])
def test_interrupted_reverse(environment, applied):
    ledger, source, destination, expected = prepare(
        environment
    )

    os.rename(source, destination)

    for phase in (
        "forward_done",
        "reverse_intent",
    ):
        ledger.append(
            phase,
            source,
            destination,
            expected,
        )

    if applied:
        os.rename(destination, source)

    result = diagnose(environment)

    assert result.status == (
        "reverse_applied"
        if applied else "reverse_not_applied"
    )

    assert result.recovery_required is True


def test_completed_rollback(environment):
    ledger, source, destination, expected = prepare(
        environment
    )

    os.rename(source, destination)

    for phase in (
        "forward_done",
        "reverse_intent",
    ):
        ledger.append(
            phase,
            source,
            destination,
            expected,
        )

    os.rename(destination, source)

    ledger.append(
        "reverse_done",
        source,
        destination,
        expected,
    )

    result = diagnose(environment)

    assert result.status == "no_pending_moves"
    assert result.completed_moves == 0


def test_both_paths_present(environment):
    ledger, source, destination, expected = prepare(
        environment
    )

    destination.write_bytes(b"unexpected")

    assert diagnose(environment).status == (
        "manual_recovery_required"
    )


def test_both_paths_missing(environment):
    ledger, source, destination, expected = prepare(
        environment
    )

    source.unlink()

    assert diagnose(environment).status == (
        "manual_recovery_required"
    )


def test_wrong_identity(environment):
    ledger, source, destination, expected = prepare(
        environment
    )

    # Keep the original inode allocated.
    os.rename(source, source.with_name("retained"))
    destination.write_bytes(b"unexpected")

    assert diagnose(environment).status == (
        "manual_recovery_required"
    )


@pytest.mark.parametrize("name", [
    ".speedy-build-station.lock",
    ".speedy-runtime-state",
    ".speedy-restore-journal.json",
    ".venv",
    ".git",
    "full-backup-archives",
])
def test_protected_paths(environment, name):
    target, incoming, rollback, control = environment

    source = incoming / name
    source.write_bytes(b"fixture")

    ledger = RestoreMoveLedger(control)

    ledger.append(
        "forward_intent",
        source,
        target / name,
        identity(source),
    )

    with pytest.raises(RestoreMoveRecoveryError):
        diagnose(environment)


def test_external_destination(environment):
    target, incoming, rollback, control = environment

    source = incoming / "file"
    source.write_bytes(b"fixture")

    ledger = RestoreMoveLedger(control)

    ledger.append(
        "forward_intent",
        source,
        control / "file",
        identity(source),
    )

    with pytest.raises(RestoreMoveRecoveryError):
        diagnose(environment)


def test_wrong_direction(environment):
    target, incoming, rollback, control = environment

    source = target / "file"
    source.write_bytes(b"fixture")

    ledger = RestoreMoveLedger(control)

    ledger.append(
        "forward_intent",
        source,
        incoming / "file",
        identity(source),
    )

    with pytest.raises(RestoreMoveRecoveryError):
        diagnose(environment)


def test_corrupt_ledger(environment):
    RestoreMoveLedger(environment[3])

    (environment[3] / LEDGER_NAME).write_bytes(
        b"corrupt\n"
    )

    with pytest.raises(RestoreMoveRecoveryError):
        diagnose(environment)


def test_missing_ledger(environment):
    with pytest.raises(RestoreMoveRecoveryError):
        diagnose(environment)


def test_overlapping_roots(environment):
    target, incoming, rollback, control = environment

    RestoreMoveLedger(control)

    with pytest.raises(RestoreMoveRecoveryError):
        diagnose_restore_moves(
            control, target, target, rollback
        )


def test_read_only(environment):
    ledger, source, destination, expected = prepare(
        environment
    )

    records = ledger.records()
    before = source.stat()

    result = diagnose(environment)

    assert ledger.records() == records
    assert source.read_bytes() == b"restored"
    assert source.stat().st_ino == before.st_ino
    assert not destination.exists()
    assert result.read_only is True
    assert result.recovery_authorized is False
    assert result.production_modified is False
