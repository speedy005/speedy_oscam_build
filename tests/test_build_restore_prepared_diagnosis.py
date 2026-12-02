"""Read-only prepared transaction diagnosis regression."""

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

def assert_blocked(sandbox):
    with pytest.raises((RuntimeError, ValueError)):
        verify_maintenance_runtime(
            sandbox / "runtime"
        )

import installer.restore_bound_recovery as bound

from installer.restore_move_ledger import RestoreMoveLedger

from installer.restore_semantic_preflight import (
    verify_restore_semantic_preflight,
)

import installer.restore_semantic_preflight as semantic

from installer.restore_move_ledger import (
    _encode,
    _validate_sequence,
)

from installer.restore_coordinated_integration import (
    run_coordinated_isolated_restore,
)

from installer.restore_crash_rollback import (
    initiate_isolated_crash_rollback,
)

from installer.restore_dynamic_recovery import (
    recover_isolated_dynamic_rollback,
    verify_isolated_dynamic_completion,
)

PREPARED_CHILD = """
from pathlib import Path
import os
import sys

import installer.restore_transaction_flow as flow

from installer.restore_coordinated_integration import (
    run_coordinated_isolated_restore,
)

sandbox = Path(sys.argv[1])
checkpoint = sys.argv[2]

original_create = flow.create_restore_journal
original_binding = flow.create_restore_binding


def create(*args, **kwargs):
    result = original_create(*args, **kwargs)

    if checkpoint == "after_journal":
        os._exit(91)

    return result


def binding(*args, **kwargs):
    if checkpoint == "before_binding":
        os._exit(91)

    result = original_binding(*args, **kwargs)

    if checkpoint == "after_binding":
        os._exit(91)

    return result


flow.create_restore_journal = create
flow.create_restore_binding = binding

run_coordinated_isolated_restore(sandbox)

raise SystemExit(92)
"""

CHECKPOINTS = [
    "after_journal",
    "before_binding",
    "after_binding",
]

def crash_prepared(sandbox, checkpoint):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            PREPARED_CHILD,
            str(sandbox),
            checkpoint,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 91, (
        result.stdout,
        result.stderr,
    )

    journal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert journal is not None
    assert journal.state == "prepared"
    assert journal.binding_sha256 is None

    return journal

def snapshot_tree(root):
    result = []

    for path in sorted(root.rglob("*")):
        info = path.lstat()

        if path.is_symlink():
            content = str(path.readlink())
        elif path.is_file():
            content = path.read_bytes()
        else:
            content = None

        result.append(
            (
                str(path.relative_to(root)),
                info.st_dev,
                info.st_ino,
                info.st_mode,
                content,
            )
        )

    return tuple(result)

def assert_original_data(sandbox):
    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "old"

    assert (
        sandbox / "restored-program" / "VERSION"
    ).read_text() == "new"

    assert (
        sandbox / "restored-runtime" / "settings"
    ).read_text() == "new"


from installer.restore_prepared_diagnosis import (
    diagnose_isolated_prepared_restore,
)


@pytest.mark.parametrize(
    "checkpoint,expected,count,binding",
    [
        ("after_journal", "journal_only", 0, False),
        (
            "before_binding",
            "preparation_incomplete",
            2,
            False,
        ),
        (
            "after_binding",
            "binding_unanchored",
            2,
            True,
        ),
    ],
)
def test_prepared_diagnosis(
    sandbox, checkpoint, expected, count, binding
):
    journal = crash_prepared(sandbox, checkpoint)

    before = snapshot_tree(sandbox)

    result = diagnose_isolated_prepared_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.status == expected
    assert result.ledger_count == count
    assert result.binding_present == binding
    assert result.original_manifest_verified
    assert result.read_only
    assert result.recovery_required
    assert not result.binding_anchored
    assert not result.startup_unlocked
    assert not result.recovery_authorized
    assert not result.production_authorized

    assert snapshot_tree(sandbox) == before

    assert_original_data(sandbox)
    assert_blocked(sandbox)


@pytest.mark.parametrize("checkpoint", CHECKPOINTS)
def test_repeat_diagnosis_is_read_only(
    sandbox, checkpoint
):
    journal = crash_prepared(sandbox, checkpoint)

    before = snapshot_tree(sandbox)

    first = diagnose_isolated_prepared_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    second = diagnose_isolated_prepared_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert first == second
    assert snapshot_tree(sandbox) == before

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal

    assert_blocked(sandbox)


@pytest.mark.parametrize("checkpoint", CHECKPOINTS)
def test_wrong_transaction_id(sandbox, checkpoint):
    journal = crash_prepared(sandbox, checkpoint)

    before = snapshot_tree(sandbox)

    wrong_id = (
        "0" * 32
        if journal.transaction_id != "0" * 32
        else "1" * 32
    )

    with pytest.raises(
        (RuntimeError, ValueError, OSError)
    ):
        diagnose_isolated_prepared_restore(
            sandbox,
            transaction_id=wrong_id,
        )

    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


@pytest.mark.parametrize("checkpoint", CHECKPOINTS)
def test_changed_original_manifest(
    sandbox, checkpoint
):
    journal = crash_prepared(sandbox, checkpoint)

    (sandbox / "program" / "VERSION").write_text(
        "unexpected modification"
    )

    before = snapshot_tree(sandbox)

    result = diagnose_isolated_prepared_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.status == "manual_recovery_required"
    assert not result.original_manifest_verified
    assert not result.recovery_authorized
    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


@pytest.mark.parametrize("checkpoint", CHECKPOINTS)
def test_busy_runtime_rejects_diagnosis(
    sandbox, checkpoint
):
    journal = crash_prepared(sandbox, checkpoint)

    before = snapshot_tree(sandbox)

    with runtime_instance_lock(sandbox / "runtime"):
        with pytest.raises(
            (RuntimeError, ValueError, OSError)
        ):
            diagnose_isolated_prepared_restore(
                sandbox,
                transaction_id=journal.transaction_id,
            )

    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
def test_damaged_prepared_ledger(sandbox, scope):
    journal = crash_prepared(
        sandbox, "before_binding"
    )

    ledger = (
        sandbox
        / "control"
        / journal.transaction_id
        / scope
        / "restore-moves.jsonl"
    )

    ledger.write_bytes(b"invalid prepared evidence\n")

    before = snapshot_tree(sandbox)

    result = diagnose_isolated_prepared_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.status == "manual_recovery_required"
    assert result.original_manifest_verified
    assert not result.recovery_authorized
    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


def test_unexpected_control_entry(sandbox):
    journal = crash_prepared(
        sandbox, "after_journal"
    )

    unexpected = sandbox / "control" / "unexpected"

    unexpected.write_text("retain evidence")

    before = snapshot_tree(sandbox)

    result = diagnose_isolated_prepared_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.status == "manual_recovery_required"
    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


@pytest.mark.parametrize(
    "damage", ["permissions", "symlink", "empty"]
)
def test_unsafe_unanchored_binding(sandbox, damage):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    binding = (
        sandbox
        / "control"
        / journal.transaction_id
        / "restore-binding.json"
    )

    if damage == "permissions":
        binding.chmod(0o644)

    elif damage == "symlink":
        retained = sandbox / "retained-binding"

        binding.rename(retained)
        binding.symlink_to(retained)

    elif damage == "empty":
        binding.write_bytes(b"")

    before = snapshot_tree(sandbox)

    result = diagnose_isolated_prepared_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.status == "manual_recovery_required"
    assert not result.binding_anchored
    assert not result.recovery_authorized
    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


def test_diagnosis_rejects_missing_journal(sandbox):
    before = snapshot_tree(sandbox)

    with pytest.raises(
        (RuntimeError, ValueError, OSError)
    ):
        diagnose_isolated_prepared_restore(
            sandbox,
            transaction_id="0" * 32,
        )

    assert snapshot_tree(sandbox) == before
