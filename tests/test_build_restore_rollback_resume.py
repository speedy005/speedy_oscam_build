"""Rollback continuation using isolated filesystem fixtures."""

import os
import stat

import pytest

from installer.restore_move_ledger import (
    RestoreMoveLedger,
    RestoreMoveLedgerError,
    _validate_sequence,
)

from installer.restore_rollback_resume import (
    resume_restore_rollback,
    RestoreRollbackResumeError,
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

    ledger = RestoreMoveLedger(roots[3])

    return (*roots[:3], ledger)


def identity(path):
    info = path.lstat()

    return (
        info.st_dev,
        info.st_ino,
        stat.S_IFMT(info.st_mode),
    )


def resume(environment):
    target, incoming, rollback, ledger = environment

    return resume_restore_rollback(
        ledger, target, incoming, rollback
    )


def prepare(environment):
    target, incoming, rollback, ledger = environment

    source = incoming / "file"
    destination = target / "file"

    source.write_bytes(b"restored")

    expected = identity(source)

    ledger.append(
        "forward_intent",
        source,
        destination,
        expected,
    )

    return source, destination, expected


def test_empty(environment):
    result = resume(environment)

    assert result.ledger_clear is True
    assert result.reversed_moves == 0


def test_cancel_unapplied_forward(environment):
    source, destination, expected = prepare(
        environment
    )

    result = resume(environment)

    assert result.resolved_intents == 1
    assert result.reversed_moves == 0
    assert source.read_bytes() == b"restored"
    assert not destination.exists()

    assert environment[3].records()[-1]["phase"] == (
        "forward_cancelled"
    )


def test_reverse_applied_forward(environment):
    source, destination, expected = prepare(
        environment
    )

    os.rename(source, destination)

    result = resume(environment)

    assert result.resolved_intents == 1
    assert result.reversed_moves == 1
    assert identity(source) == expected
    assert not destination.exists()


def test_reverse_completed_forward(environment):
    source, destination, expected = prepare(
        environment
    )

    os.rename(source, destination)

    environment[3].append(
        "forward_done",
        source,
        destination,
        expected,
    )

    result = resume(environment)

    assert result.reversed_moves == 1
    assert result.resolved_intents == 0
    assert source.exists()


@pytest.mark.parametrize("applied", [False, True])
def test_resume_interrupted_reverse(environment, applied):
    source, destination, expected = prepare(
        environment
    )

    os.rename(source, destination)

    ledger = environment[3]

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

    result = resume(environment)

    assert result.resolved_intents == 1
    assert result.ledger_clear is True
    assert identity(source) == expected
    assert not destination.exists()


@pytest.mark.parametrize("interruption", [
    "original_intent",
    "original_moved",
    "original_done",
    "replacement_intent",
    "replacement_moved",
    "replacement_done",
])
def test_replace_interruption(environment, interruption):
    target, incoming, rollback, ledger = environment

    original = target / "file"
    restored = incoming / "file"
    retained = rollback / "file"

    original.write_bytes(b"original")
    restored.write_bytes(b"replacement")

    original_id = identity(original)
    restored_id = identity(restored)

    ledger.append(
        "forward_intent",
        original,
        retained,
        original_id,
    )

    if interruption != "original_intent":
        os.rename(original, retained)

    if interruption not in {
        "original_intent",
        "original_moved",
    }:
        ledger.append(
            "forward_done",
            original,
            retained,
            original_id,
        )

    if interruption.startswith("replacement"):
        ledger.append(
            "forward_intent",
            restored,
            original,
            restored_id,
        )

    if interruption in {
        "replacement_moved",
        "replacement_done",
    }:
        os.rename(restored, original)

    if interruption == "replacement_done":
        ledger.append(
            "forward_done",
            restored,
            original,
            restored_id,
        )

    result = resume(environment)

    assert result.ledger_clear is True
    assert original.read_bytes() == b"original"
    assert restored.read_bytes() == b"replacement"
    assert identity(original) == original_id
    assert identity(restored) == restored_id
    assert not retained.exists()

    assert _validate_sequence(
        ledger.records()
    ) == (None, ())


def test_ambiguous_state(environment):
    source, destination, expected = prepare(
        environment
    )

    destination.write_bytes(b"conflict")

    records = environment[3].records()

    with pytest.raises(RestoreRollbackResumeError):
        resume(environment)

    assert source.read_bytes() == b"restored"
    assert destination.read_bytes() == b"conflict"
    assert environment[3].records() == records


def test_missing_entries(environment):
    source, destination, expected = prepare(
        environment
    )

    source.unlink()

    with pytest.raises(RestoreRollbackResumeError):
        resume(environment)


def test_repeat_resume(environment):
    source, destination, expected = prepare(
        environment
    )

    os.rename(source, destination)

    resume(environment)

    records = environment[3].records()

    result = resume(environment)

    assert result.reversed_moves == 0
    assert result.resolved_intents == 0
    assert environment[3].records() == records


def test_rollback_failure_can_resume(
    environment, monkeypatch
):
    source, destination, expected = prepare(
        environment
    )

    os.rename(source, destination)

    real_rename = os.rename

    def fail(*args):
        raise OSError("Simulated rollback failure")

    monkeypatch.setattr(os, "rename", fail)

    with pytest.raises(RestoreRollbackResumeError):
        resume(environment)

    assert destination.exists()

    assert environment[3].records()[-1]["phase"] == (
        "reverse_intent"
    )

    monkeypatch.setattr(os, "rename", real_rename)

    result = resume(environment)

    assert result.ledger_clear is True
    assert identity(source) == expected


def test_cancel_requires_matching_intent(environment):
    source, destination, expected = prepare(
        environment
    )

    ledger = environment[3]

    with pytest.raises(RestoreMoveLedgerError):
        ledger.append(
            "forward_cancelled",
            source,
            destination,
            (expected[0], expected[1] + 1, expected[2]),
        )


def test_cancel_without_intent(environment):
    target, incoming, rollback, ledger = environment

    with pytest.raises(RestoreMoveLedgerError):
        ledger.append(
            "forward_cancelled",
            incoming / "file",
            target / "file",
            (1, 2, stat.S_IFREG),
        )


def test_production_not_authorized(environment):
    result = resume(environment)

    assert result.production_authorized is False
    assert result.startup_unlocked is False


def test_completed_move_identity_conflict(environment):
    source, destination, expected = prepare(
        environment
    )

    os.rename(source, destination)

    ledger = environment[3]

    ledger.append(
        "forward_done",
        source,
        destination,
        expected,
    )

    os.rename(
        destination,
        destination.with_name("retained"),
    )

    destination.write_bytes(b"unexpected")

    with pytest.raises(RestoreRollbackResumeError):
        resume(environment)

    assert destination.read_bytes() == b"unexpected"
    assert not source.exists()



def test_reopen_and_resume(environment):
    target, incoming, rollback, ledger = environment

    source, destination, expected = prepare(
        environment
    )

    os.rename(source, destination)

    reopened = RestoreMoveLedger.reopen(ledger.root)

    result = resume_restore_rollback(
        reopened, target, incoming, rollback
    )

    assert result.ledger_clear is True
    assert identity(source) == expected
    assert not destination.exists()


def test_reopen_missing_ledger(tmp_path):
    with pytest.raises(FileNotFoundError):
        RestoreMoveLedger.reopen(tmp_path)


def test_reopen_corrupt_ledger(environment):
    from installer.restore_move_ledger import LEDGER_NAME

    ledger = environment[3]

    (ledger.root / LEDGER_NAME).write_bytes(
        b"corrupt\n"
    )

    with pytest.raises(RestoreMoveLedgerError):
        RestoreMoveLedger.reopen(ledger.root)
