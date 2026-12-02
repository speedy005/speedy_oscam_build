"""Persistent write-ahead move ledger regression."""

import os
import stat

import pytest

from installer.restore_move_ledger import (
    LEDGER_NAME,
    RestoreMoveLedger,
    RestoreMoveLedgerError,
    inspect_move_ledger,
)

from installer.restore_exchange import (
    ReversibleExchange,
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


def test_empty(environment):
    ledger = RestoreMoveLedger(environment[3])
    assert ledger.records() == ()


def test_private_mode(environment):
    RestoreMoveLedger(environment[3])

    path = environment[3] / LEDGER_NAME

    assert stat.S_IMODE(
        path.stat().st_mode
    ) == 0o600


def test_existing_ledger_not_overwritten(environment):
    RestoreMoveLedger(environment[3])

    with pytest.raises(FileExistsError):
        RestoreMoveLedger(environment[3])


def test_intent_persisted(environment):
    target, incoming, rollback, control = environment

    ledger = RestoreMoveLedger(control)

    ledger.append(
        "forward_intent",
        incoming / "file",
        target / "file",
        (1, 2, stat.S_IFREG),
    )

    records = inspect_move_ledger(control)

    assert len(records) == 1
    assert records[0]["phase"] == "forward_intent"


def test_unmatched_completion(environment):
    target, incoming, rollback, control = environment
    ledger = RestoreMoveLedger(control)

    with pytest.raises(RestoreMoveLedgerError):
        ledger.append(
            "forward_done",
            incoming / "file",
            target / "file",
            (1, 2, stat.S_IFREG),
        )

    assert ledger.records() == ()


def test_exchange_records(environment):
    target, incoming, rollback, control = environment

    (target / "file").write_bytes(b"old")
    (incoming / "file").write_bytes(b"new")

    ledger = RestoreMoveLedger(control)

    with ReversibleExchange(
        target,
        incoming,
        rollback,
        ledger=ledger,
    ) as transaction:

        transaction.apply("file", "replace")

        assert (target / "file").read_bytes() == b"new"

        assert [
            record["phase"]
            for record in ledger.records()
        ] == [
            "forward_intent",
            "forward_done",
            "forward_intent",
            "forward_done",
        ]

    assert (target / "file").read_bytes() == b"old"

    assert [
        record["phase"]
        for record in ledger.records()
    ] == [
        "forward_intent",
        "forward_done",
        "forward_intent",
        "forward_done",
        "reverse_intent",
        "reverse_done",
        "reverse_intent",
        "reverse_done",
    ]


@pytest.mark.parametrize("operation", [
    "create", "replace", "remove",
])
def test_exchange_operations(environment, operation):
    target, incoming, rollback, control = environment

    if operation != "create":
        (target / "file").write_bytes(b"old")

    if operation != "remove":
        (incoming / "file").write_bytes(b"new")

    ledger = RestoreMoveLedger(control)

    with ReversibleExchange(
        target, incoming, rollback, ledger=ledger
    ) as transaction:
        transaction.apply("file", operation)

    assert len(ledger.records()) == (
        8 if operation == "replace" else 4
    )


def test_intent_before_rename(environment, monkeypatch):
    target, incoming, rollback, control = environment

    (incoming / "file").write_bytes(b"new")

    ledger = RestoreMoveLedger(control)
    real_rename = os.rename

    def checked_rename(source, destination):
        assert ledger.records()[-1]["phase"] in {
            "forward_intent",
            "reverse_intent",
        }

        return real_rename(source, destination)

    monkeypatch.setattr(os, "rename", checked_rename)

    with ReversibleExchange(
        target, incoming, rollback, ledger=ledger
    ) as transaction:
        transaction.apply("file", "create")


def test_rename_failure_retains_intent(
    environment, monkeypatch
):
    target, incoming, rollback, control = environment

    (incoming / "file").write_bytes(b"new")

    ledger = RestoreMoveLedger(control)

    def fail(*args):
        raise OSError("Simulated rename failure")

    monkeypatch.setattr(os, "rename", fail)

    with pytest.raises(OSError):
        with ReversibleExchange(
            target, incoming, rollback, ledger=ledger
        ) as transaction:
            transaction.apply("file", "create")

    assert (incoming / "file").exists()
    assert not (target / "file").exists()

    assert ledger.records()[-1]["phase"] == (
        "forward_intent"
    )


@pytest.mark.parametrize("raw", [
    b"invalid\n",
    b'{"document":',
    b"{}\n",
])
def test_corrupt_ledger(environment, raw):
    ledger = RestoreMoveLedger(environment[3])

    path = environment[3] / LEDGER_NAME
    path.write_bytes(raw)

    with pytest.raises(RestoreMoveLedgerError):
        ledger.records()


def test_unsafe_permissions(environment):
    ledger = RestoreMoveLedger(environment[3])

    (environment[3] / LEDGER_NAME).chmod(0o644)

    with pytest.raises(RestoreMoveLedgerError):
        ledger.records()


def test_no_symlink_following(environment):
    ledger = RestoreMoveLedger(environment[3])

    path = environment[3] / LEDGER_NAME
    path.unlink()
    path.symlink_to("missing")

    with pytest.raises(OSError):
        ledger.records()


def test_inspection_read_only(environment):
    ledger = RestoreMoveLedger(environment[3])
    path = environment[3] / LEDGER_NAME

    before = path.stat()

    inspect_move_ledger(environment[3])

    after = path.stat()

    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns
    assert before.st_size == after.st_size


def test_invalid_rollback_order(environment):
    target, incoming, rollback, control = environment
    ledger = RestoreMoveLedger(control)

    identity = (1, 2, stat.S_IFREG)

    for phase in (
        "forward_intent", "forward_done"
    ):
        ledger.append(
            phase,
            incoming / "one",
            target / "one",
            identity,
        )

    with pytest.raises(RestoreMoveLedgerError):
        ledger.append(
            "reverse_intent",
            incoming / "two",
            target / "two",
            identity,
        )


def test_identity_mismatch(environment):
    target, incoming, rollback, control = environment
    ledger = RestoreMoveLedger(control)

    ledger.append(
        "forward_intent",
        incoming / "file",
        target / "file",
        (1, 2, stat.S_IFREG),
    )

    with pytest.raises(RestoreMoveLedgerError):
        ledger.append(
            "forward_done",
            incoming / "file",
            target / "file",
            (1, 3, stat.S_IFREG),
        )
