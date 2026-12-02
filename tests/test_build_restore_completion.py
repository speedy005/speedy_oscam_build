"""Terminal restore verification using isolated fixtures."""

import hashlib
import json
import os
import stat

import pytest

from installer.backup_manifest import (
    prepare_backup_manifest,
)

from installer.restore_journal import (
    create_restore_journal,
    advance_restore_journal,
    inspect_restore_journal,
)

from installer.restore_move_ledger import (
    RestoreMoveLedger,
)

from installer.restore_completion import (
    verify_restore_completion,
    RestoreCompletionError,
)


def digest(program, runtime):
    manifest = prepare_backup_manifest(
        program, runtime
    )

    document = json.loads(manifest.document)

    document["excluded"] = [
        entry
        for entry in document["excluded"]
        if entry not in {
            "runtime/.speedy-build-station.lock",
            "runtime/.speedy-runtime-state",
            "runtime/.speedy-restore-journal.json",
        }
    ]

    raw = json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii") + b"\n"

    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def environment(tmp_path):
    program = tmp_path / "program"
    runtime = tmp_path / "runtime"

    for root in (program, runtime):
        root.mkdir(mode=0o700)

    (program / "VERSION").write_text("1.0.0\n")
    (runtime / "settings.json").write_text("{}\n")

    expected = digest(program, runtime)

    journal = create_restore_journal(
        runtime, expected, expected
    )

    control = tmp_path / journal.transaction_id
    control.mkdir(mode=0o700)

    exchanges = []

    for name, target in (
        ("program", program),
        ("runtime", runtime),
    ):
        ledger_root = control / name
        incoming = tmp_path / (name + "-incoming")
        rollback = tmp_path / (name + "-rollback")

        for root in (
            ledger_root, incoming, rollback
        ):
            root.mkdir(mode=0o700)

        RestoreMoveLedger(ledger_root)

        exchanges.append(
            (
                ledger_root,
                target,
                incoming,
                rollback,
            )
        )

    return {
        "program_root": program,
        "runtime_root": runtime,
        "control_root": control,
        "exchanges": tuple(exchanges),
        "transaction_id": journal.transaction_id,
    }


def terminal(environment, state):
    runtime = environment["runtime_root"]
    journal = inspect_restore_journal(runtime)

    phases = (
        ("rolling_back", "rolled_back")
        if state == "rolled_back"
        else ("applying", "verifying", "committed")
    )

    for phase in phases:
        journal = advance_restore_journal(
            runtime, journal, phase
        )

    return journal


@pytest.mark.parametrize("state", [
    "committed",
    "rolled_back",
])
def test_terminal_verification(environment, state):
    journal = terminal(environment, state)

    result = verify_restore_completion(
        **environment
    )

    assert result.state == state
    assert result.transaction_id == journal.transaction_id
    assert result.manifest_verified is True
    assert result.ledger_verified is True
    assert result.runtime_lock_acquired is True


def test_nonterminal_rejected(environment):
    with pytest.raises(
        RestoreCompletionError,
        match="not terminal",
    ):
        verify_restore_completion(**environment)


@pytest.mark.parametrize("scope,name", [
    ("program_root", "VERSION"),
    ("runtime_root", "settings.json"),
])
def test_modified_content(environment, scope, name):
    terminal(environment, "rolled_back")

    (environment[scope] / name).write_bytes(
        b"unexpected content"
    )

    with pytest.raises(
        RestoreCompletionError,
        match="manifest mismatch",
    ):
        verify_restore_completion(**environment)


def test_added_file(environment):
    terminal(environment, "committed")

    (environment["runtime_root"] / "unexpected").touch()

    with pytest.raises(
        RestoreCompletionError,
        match="manifest mismatch",
    ):
        verify_restore_completion(**environment)


def test_removed_file(environment):
    terminal(environment, "rolled_back")

    (environment["program_root"] / "VERSION").unlink()

    with pytest.raises(
        RestoreCompletionError,
        match="manifest mismatch",
    ):
        verify_restore_completion(**environment)


def test_permission_change(environment):
    terminal(environment, "rolled_back")

    (environment["program_root"] / "VERSION").chmod(
        0o700
    )

    with pytest.raises(
        RestoreCompletionError,
        match="manifest mismatch",
    ):
        verify_restore_completion(**environment)


def test_wrong_transaction(environment):
    terminal(environment, "rolled_back")

    environment["transaction_id"] = "0" * 32

    with pytest.raises(RestoreCompletionError):
        verify_restore_completion(**environment)


def test_missing_exchange(environment):
    terminal(environment, "rolled_back")

    environment["exchanges"] = (
        environment["exchanges"][0],
    )

    with pytest.raises(RestoreCompletionError):
        verify_restore_completion(**environment)


def test_duplicate_exchange(environment):
    terminal(environment, "rolled_back")

    exchange = environment["exchanges"][0]

    environment["exchanges"] = (exchange, exchange)

    with pytest.raises(RestoreCompletionError):
        verify_restore_completion(**environment)


def test_unresolved_intent(environment):
    terminal(environment, "committed")

    ledger_root, target, incoming, rollback = (
        environment["exchanges"][0]
    )

    source = incoming / "file"
    source.write_bytes(b"fixture")

    info = source.lstat()

    ledger = RestoreMoveLedger.reopen(ledger_root)

    ledger.append(
        "forward_intent",
        source,
        target / "file",
        (
            info.st_dev,
            info.st_ino,
            stat.S_IFMT(info.st_mode),
        ),
    )

    with pytest.raises(
        RestoreCompletionError,
        match="Unresolved",
    ):
        verify_restore_completion(**environment)


def test_rollback_retained_files(environment):
    terminal(environment, "rolled_back")

    rollback = environment["exchanges"][0][3]

    (rollback / "retained").write_bytes(b"original")

    with pytest.raises(
        RestoreCompletionError,
        match="Rollback evidence incomplete",
    ):
        verify_restore_completion(**environment)


def test_corrupt_ledger(environment):
    from installer.restore_move_ledger import (
        LEDGER_NAME,
    )

    terminal(environment, "rolled_back")

    ledger_root = environment["exchanges"][0][0]

    (ledger_root / LEDGER_NAME).write_bytes(
        b"corrupt\n"
    )

    with pytest.raises(RestoreCompletionError):
        verify_restore_completion(**environment)


def test_runtime_lock_busy(environment):
    from app.core.instance_lock import (
        runtime_instance_lock,
    )

    terminal(environment, "rolled_back")

    with runtime_instance_lock(
        environment["runtime_root"]
    ):
        with pytest.raises(RestoreCompletionError):
            verify_restore_completion(**environment)


def test_journal_preserved(environment):
    journal = terminal(environment, "rolled_back")

    result = verify_restore_completion(
        **environment
    )

    assert inspect_restore_journal(
        environment["runtime_root"]
    ) == journal

    assert result.journal_removed is False
    assert result.startup_unlocked is False
    assert result.production_authorized is False


def test_repeat_verification(environment):
    terminal(environment, "rolled_back")

    first = verify_restore_completion(
        **environment
    )

    second = verify_restore_completion(
        **environment
    )

    assert first == second


def test_staging_overlap(environment):
    terminal(environment, "rolled_back")

    first, second = environment["exchanges"]

    environment["exchanges"] = (
        first,
        (
            second[0],
            second[1],
            first[2],
            second[3],
        ),
    )

    with pytest.raises(RestoreCompletionError):
        verify_restore_completion(**environment)
