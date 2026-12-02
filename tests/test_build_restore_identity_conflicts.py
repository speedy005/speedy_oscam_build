"""Fail-closed semantic identity conflict regression."""

import pytest

from pathlib import Path

from tempfile import TemporaryDirectory

import subprocess

import sys

from installer.maintenance_integration import (
    verify_maintenance_runtime,
)

from installer.restore_crash_rollback import (
    recover_isolated_interrupted_restore,
)

from installer.restore_dynamic_recovery import (
    release_isolated_dynamic_completion,
)

from installer.restore_journal import (
    inspect_restore_journal,
)

from installer.restore_transaction_binding import (
    resolve_isolated_restore_exchanges,
)

from installer.maintenance_lock import runtime_instance_lock

from installer.restore_move_ledger import LEDGER_NAME

CHILD = """
from pathlib import Path
import os
import sys

from installer.restore_coordinated_integration import (
    run_coordinated_isolated_restore,
)

from installer.restore_crash_rollback import (
    recover_isolated_interrupted_restore,
)

sandbox = Path(sys.argv[1])
direction = sys.argv[2]
position = sys.argv[3]
selected_move = int(sys.argv[4])
transaction_id = sys.argv[5]

original_rename = os.rename
moves = 0


def rename(source, destination, *args, **kwargs):
    global moves

    source = Path(source)
    destination = Path(destination)

    forward = (
        destination.parent.name == "rollback"
        or source.parent.name == "incoming"
    )

    reverse = (
        source.parent.name == "rollback"
        or destination.parent.name == "incoming"
    )

    selected = (
        direction == "forward" and forward
        or direction == "reverse" and reverse
    )

    if selected:
        moves += 1

        if moves == selected_move:
            if position == "before":
                os._exit(91)

            result = original_rename(
                source, destination, *args, **kwargs
            )

            os._exit(91)

    return original_rename(
        source, destination, *args, **kwargs
    )


os.rename = rename

if direction == "forward":
    run_coordinated_isolated_restore(sandbox)
else:
    recover_isolated_interrupted_restore(
        sandbox,
        transaction_id=transaction_id,
    )

raise SystemExit(92)
"""

@pytest.fixture
def sandbox():
    with TemporaryDirectory(
        prefix="speedy-restore-integration-"
    ) as directory:

        root = Path(directory).resolve()

        for name in (
            "program",
            "runtime",
            "control",
            "restored-program",
            "restored-runtime",
        ):
            (root / name).mkdir(mode=0o700)

        (root / "program" / "VERSION").write_text("old")
        (root / "runtime" / "settings").write_text("old")

        (
            root / "restored-program" / "VERSION"
        ).write_text("new")

        (
            root / "restored-runtime" / "settings"
        ).write_text("new")

        yield root

def crash(
    sandbox,
    direction,
    position,
    selected_move=1,
    transaction_id="",
):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            CHILD,
            str(sandbox),
            direction,
            position,
            str(selected_move),
            transaction_id,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 91, (
        result.returncode,
        result.stdout,
        result.stderr,
    )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal is not None
    assert journal.binding_sha256 is not None

    return journal

def assert_blocked(sandbox):
    with pytest.raises((RuntimeError, ValueError)):
        verify_maintenance_runtime(
            sandbox / "runtime"
        )

def prepare_interrupted(sandbox):
    journal = crash(
        sandbox,
        "forward",
        "after",
        4,
    )

    assert journal.state == "applying"

    exchanges = resolve_isolated_restore_exchanges(
        sandbox,
        journal.transaction_id,
        journal.binding_sha256,
    )

    ledgers = {
        target.name: ledger_root / LEDGER_NAME
        for ledger_root, target, incoming, rollback
        in exchanges
    }

    assert set(ledgers) == {"program", "runtime"}

    for ledger in ledgers.values():
        assert ledger.is_file()
        assert ledger.stat().st_size > 0

    return journal, ledgers

def ledger_snapshot(ledger):
    if ledger.is_symlink():
        return (
            "symlink",
            str(ledger.readlink()),
            ledger.read_bytes(),
        )

    if not ledger.exists():
        return ("missing",)

    return (
        "file",
        ledger.stat().st_mode,
        ledger.read_bytes(),
    )

import installer.restore_bound_recovery as bound

def exchange_snapshot(sandbox, journal):
    exchanges = resolve_isolated_restore_exchanges(
        sandbox,
        journal.transaction_id,
        journal.binding_sha256,
    )

    result = {}

    for ledger_root, target, incoming, rollback in exchanges:
        for root in (target, incoming, rollback):
            entries = []

            for path in sorted(root.rglob("*")):
                if path.name.startswith(".speedy-"):
                    continue

                relative = str(path.relative_to(root))
                info = path.lstat()

                if path.is_symlink():
                    content = str(path.readlink())
                elif path.is_file():
                    content = path.read_bytes()
                else:
                    content = None

                entries.append(
                    (
                        relative,
                        info.st_ino,
                        info.st_mode,
                        content,
                    )
                )

            result[str(root)] = tuple(entries)

    return result

from installer.restore_move_ledger import RestoreMoveLedger

from installer.restore_semantic_preflight import (
    verify_restore_semantic_preflight,
)


import installer.restore_semantic_preflight as semantic

from installer.restore_move_ledger import (
    _encode,
    _validate_sequence,
)


def select_scope(sandbox, journal, scope):
    exchanges = resolve_isolated_restore_exchanges(
        sandbox,
        journal.transaction_id,
        journal.binding_sha256,
    )

    selected = [
        item for item in exchanges
        if item[1].name == scope
    ]

    assert len(selected) == 1

    return selected[0]


def scope_paths(sandbox, journal, scope):
    ledger_root, target, incoming, rollback = select_scope(
        sandbox, journal, scope
    )

    name = {
        "program": "VERSION",
        "runtime": "settings",
    }[scope]

    return (
        ledger_root,
        target / name,
        incoming / name,
        rollback / name,
    )


def assert_recovery_refused(
    sandbox, journal, ledgers, monkeypatch
):
    before = exchange_snapshot(sandbox, journal)

    ledger_before = {
        name: ledger_snapshot(path)
        for name, path in ledgers.items()
    }

    calls = []

    def forbidden(*args, **kwargs):
        calls.append("rollback")

        pytest.fail(
            "Rollback started with invalid identity evidence"
        )

    monkeypatch.setattr(
        bound,
        "resume_restore_rollback",
        forbidden,
    )

    for _ in range(2):
        with pytest.raises(
            (RuntimeError, ValueError, OSError)
        ):
            recover_isolated_interrupted_restore(
                sandbox,
                transaction_id=journal.transaction_id,
            )

        assert calls == []

        assert (
            exchange_snapshot(sandbox, journal)
            == before
        )

        assert {
            name: ledger_snapshot(path)
            for name, path in ledgers.items()
        } == ledger_before

        current = inspect_restore_journal(
            sandbox / "runtime"
        )

        assert current is not None

        assert current.state in {
            "applying",
            "rolling_back",
        }

        assert (
            current.transaction_id
            == journal.transaction_id
        )

        assert (
            current.binding_sha256
            == journal.binding_sha256
        )

        assert_blocked(sandbox)

        with pytest.raises(
            (RuntimeError, ValueError, OSError)
        ):
            release_isolated_dynamic_completion(
                sandbox,
                transaction_id=journal.transaction_id,
            )

        with runtime_instance_lock(
            sandbox / "runtime"
        ):
            pass


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
@pytest.mark.parametrize(
    "conflict",
    [
        "replaced_target_inode",
        "replaced_original_inode",
        "missing_target",
        "missing_original",
        "occupied_incoming",
        "target_symlink",
        "original_symlink",
        "target_directory",
    ],
)
def test_filesystem_identity_conflict(
    sandbox, scope, conflict, monkeypatch
):
    journal, ledgers = prepare_interrupted(sandbox)

    _, target, incoming, original = scope_paths(
        sandbox, journal, scope
    )

    assert target.is_file()
    assert original.is_file()
    assert not incoming.exists()

    # Preserve displaced entries outside exchange roots.
    retained = sandbox / "retained-conflict-evidence"

    if conflict == "replaced_target_inode":
        target.rename(retained)
        target.write_bytes(retained.read_bytes())

        assert (
            target.stat().st_ino
            != retained.stat().st_ino
        )

    elif conflict == "replaced_original_inode":
        original.rename(retained)
        original.write_bytes(retained.read_bytes())

        assert (
            original.stat().st_ino
            != retained.stat().st_ino
        )

    elif conflict == "missing_target":
        target.rename(retained)

    elif conflict == "missing_original":
        original.rename(retained)

    elif conflict == "occupied_incoming":
        incoming.write_text("unexpected destination")

    elif conflict == "target_symlink":
        target.rename(retained)
        target.symlink_to(retained)

    elif conflict == "original_symlink":
        original.rename(retained)
        original.symlink_to(retained)

    elif conflict == "target_directory":
        target.rename(retained)
        target.mkdir(mode=0o700)

    else:
        pytest.fail(f"Unknown conflict: {conflict}")

    assert_recovery_refused(
        sandbox, journal, ledgers, monkeypatch
    )


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
@pytest.mark.parametrize(
    "field",
    ["device", "inode", "protected_path"],
)
def test_valid_checksum_invalid_semantics(
    sandbox, scope, field, monkeypatch
):
    journal, ledgers = prepare_interrupted(sandbox)

    ledger_root, target, incoming, rollback = select_scope(
        sandbox, journal, scope
    )

    ledger = RestoreMoveLedger.reopen(ledger_root)

    records = ledger.records()

    assert records

    first = records[0]

    selected = (
        first["source"],
        first["destination"],
        tuple(first["identity"]),
    )

    modified = []

    for record in records:
        updated = dict(record)

        move = (
            record["source"],
            record["destination"],
            tuple(record["identity"]),
        )

        if move == selected:
            identity = list(record["identity"])

            if field == "device":
                identity[0] += 1

            elif field == "inode":
                identity[1] += 1 << 60

            elif field == "protected_path":
                updated["source"] = str(
                    Path(record["source"]).with_name(
                        ".speedy-build-station.lock"
                    )
                )

                updated["destination"] = str(
                    Path(record["destination"]).with_name(
                        ".speedy-build-station.lock"
                    )
                )

            updated["identity"] = identity

        modified.append(updated)

    _validate_sequence(modified)

    # Recalculate checksums so structural integrity remains valid.
    ledgers[scope].write_bytes(
        b"".join(
            _encode(record)
            for record in modified
        )
    )

    reopened = RestoreMoveLedger.reopen(ledger_root)

    assert reopened.records() == tuple(modified)

    assert_recovery_refused(
        sandbox, journal, ledgers, monkeypatch
    )


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
def test_mount_guard_conflict_before_rollback(
    sandbox, scope, monkeypatch
):
    journal, ledgers = prepare_interrupted(sandbox)

    _, target, incoming, rollback = select_scope(
        sandbox, journal, scope
    )

    original = semantic.require_unmounted_exchange

    def reject_selected(root, name):
        if root == rollback:
            raise ValueError(
                "Simulated mounted exchange entry"
            )

        return original(root, name)

    monkeypatch.setattr(
        semantic,
        "require_unmounted_exchange",
        reject_selected,
    )

    assert_recovery_refused(
        sandbox, journal, ledgers, monkeypatch
    )


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
def test_identity_conflict_retry(
    sandbox, scope
):
    journal, ledgers = prepare_interrupted(sandbox)

    _, target, incoming, original = scope_paths(
        sandbox, journal, scope
    )

    retained = sandbox / "retained-original-identity"

    identity = original.stat().st_ino

    original.rename(retained)

    original.write_bytes(retained.read_bytes())

    assert original.stat().st_ino != identity

    before = exchange_snapshot(sandbox, journal)

    with pytest.raises(
        (RuntimeError, ValueError, OSError)
    ):
        recover_isolated_interrupted_restore(
            sandbox,
            transaction_id=journal.transaction_id,
        )

    assert (
        exchange_snapshot(sandbox, journal)
        == before
    )

    assert_blocked(sandbox)

    # Test-only restoration of the exact original inode.
    original.unlink()
    retained.rename(original)

    assert original.stat().st_ino == identity

    result = recover_isolated_interrupted_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.manifest_verified
    assert result.ledger_clear
    assert not result.startup_unlocked
    assert not result.production_authorized

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "old"

    assert_blocked(sandbox)
