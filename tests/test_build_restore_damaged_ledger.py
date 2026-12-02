"""Fail-closed recovery with damaged persistent move ledgers."""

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


def damage_ledger(ledger, damage):
    original = ledger.read_bytes()

    if damage == "invalid_json":
        ledger.write_bytes(b"invalid journal\n")

    elif damage == "truncated":
        ledger.write_bytes(original[:-5])

    elif damage == "appended_garbage":
        ledger.write_bytes(
            original + b"invalid trailing record\n"
        )

    elif damage == "missing":
        ledger.unlink()

    elif damage == "unsafe_permissions":
        ledger.chmod(0o644)

    elif damage == "symlink":
        replacement = ledger.with_name(
            "retained-original-ledger.jsonl"
        )

        ledger.rename(replacement)
        ledger.symlink_to(replacement.name)

    else:
        pytest.fail(f"Unknown damage: {damage}")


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


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
@pytest.mark.parametrize(
    "damage",
    [
        "invalid_json",
        "truncated",
        "appended_garbage",
        "missing",
        "unsafe_permissions",
        "symlink",
    ],
)
def test_damaged_ledger_blocks_recovery(
    sandbox, scope, damage
):
    journal, ledgers = prepare_interrupted(sandbox)

    ledger = ledgers[scope]

    damage_ledger(ledger, damage)

    damaged = ledger_snapshot(ledger)

    for _ in range(2):
        with pytest.raises((RuntimeError, ValueError, OSError)):
            recover_isolated_interrupted_restore(
                sandbox,
                transaction_id=journal.transaction_id,
            )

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

        assert ledger_snapshot(ledger) == damaged

        assert_blocked(sandbox)

        with pytest.raises((RuntimeError, ValueError, OSError)):
            release_isolated_dynamic_completion(
                sandbox,
                transaction_id=journal.transaction_id,
            )

        assert ledger_snapshot(ledger) == damaged

        with runtime_instance_lock(
            sandbox / "runtime"
        ):
            pass


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
def test_recovery_after_exact_evidence_restoration(
    sandbox, scope
):
    journal, ledgers = prepare_interrupted(sandbox)

    ledger = ledgers[scope]

    original = ledger.read_bytes()

    ledger.write_bytes(b"damaged evidence\n")

    with pytest.raises((RuntimeError, ValueError, OSError)):
        recover_isolated_interrupted_restore(
            sandbox,
            transaction_id=journal.transaction_id,
        )

    assert_blocked(sandbox)

    # Test-only restoration of the exact original bytes.
    ledger.write_bytes(original)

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

    terminal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert terminal.state == "rolled_back"

    assert_blocked(sandbox)


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
def test_damaged_terminal_ledger_blocks_release(
    sandbox, scope
):
    journal, ledgers = prepare_interrupted(sandbox)

    recover_isolated_interrupted_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    terminal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert terminal.state == "rolled_back"

    ledger = ledgers[scope]

    ledger.write_bytes(b"damaged terminal ledger\n")

    damaged = ledger_snapshot(ledger)

    with pytest.raises((RuntimeError, ValueError, OSError)):
        release_isolated_dynamic_completion(
            sandbox,
            transaction_id=journal.transaction_id,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == terminal

    assert ledger_snapshot(ledger) == damaged

    assert_blocked(sandbox)
