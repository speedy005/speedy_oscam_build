"""Controlled prepared restore abort regression."""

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

import hashlib

import json

from installer.restore_transaction_binding import (
    _encode as encode_binding,
    resolve_isolated_restore_exchanges,
)

def binding_path(sandbox, journal):
    return (
        sandbox
        / "control"
        / journal.transaction_id
        / "restore-binding.json"
    )

def incoming_root(sandbox, journal, scope):
    binding = binding_path(sandbox, journal)

    digest = hashlib.sha256(
        binding.read_bytes()
    ).hexdigest()

    exchanges = resolve_isolated_restore_exchanges(
        sandbox,
        journal.transaction_id,
        digest,
    )

    selected = [
        incoming
        for _, target, incoming, _ in exchanges
        if target.name == scope
    ]

    assert len(selected) == 1

    return selected[0]


from installer.restore_prepared_abort import (
    abort_isolated_prepared_restore,
)

from installer.restore_journal import (
    encode_restore_journal,
    decode_restore_journal,
    advance_restore_journal,
)

from installer.maintenance_lock import (
    runtime_instance_lock,
)

from app.core.restore_guard import RESTORE_JOURNAL


def retained_snapshot(sandbox):
    return tuple(
        entry
        for entry in snapshot_tree(sandbox)
        if str(entry[0]) != f"runtime/{RESTORE_JOURNAL}"
    )


def abort_prepared(sandbox, journal):
    return abort_isolated_prepared_restore(
        sandbox,
        transaction_id=journal.transaction_id,
        confirmed=True,
    )


def assert_refused(sandbox, journal):
    before = snapshot_tree(sandbox)

    with pytest.raises(
        (RuntimeError, ValueError, OSError)
    ):
        abort_prepared(sandbox, journal)

    assert snapshot_tree(sandbox) == before

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal

    assert_blocked(sandbox)


def test_controlled_prepared_abort(sandbox):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    before = retained_snapshot(sandbox)

    result = abort_prepared(sandbox, journal)

    assert result.state == "aborted"
    assert result.journal_persisted
    assert result.original_data_preserved
    assert result.evidence_retained
    assert not result.rollback_performed
    assert not result.startup_unlocked
    assert not result.production_authorized

    terminal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert terminal.state == "aborted"
    assert terminal.revision == 1
    assert terminal.binding_sha256 is None

    assert terminal.abort_evidence_sha256 == (
        hashlib.sha256(
            binding_path(sandbox, journal).read_bytes()
        ).hexdigest()
    )

    assert terminal.transaction_id == journal.transaction_id
    assert terminal.current_sha256 == journal.current_sha256
    assert terminal.restored_sha256 == journal.restored_sha256

    assert decode_restore_journal(
        encode_restore_journal(terminal)
    ) == terminal

    assert retained_snapshot(sandbox) == before

    assert_original_data(sandbox)
    assert_blocked(sandbox)


@pytest.mark.parametrize(
    "checkpoint",
    ["after_journal", "before_binding"],
)
def test_incomplete_abort_refused(
    sandbox, checkpoint
):
    journal = crash_prepared(sandbox, checkpoint)
    assert_refused(sandbox, journal)


@pytest.mark.parametrize(
    "confirmation",
    [False, None, 1, "yes"],
)
def test_abort_requires_confirmation(
    sandbox, confirmation
):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    before = snapshot_tree(sandbox)

    with pytest.raises(
        (RuntimeError, ValueError, OSError)
    ):
        abort_isolated_prepared_restore(
            sandbox,
            transaction_id=journal.transaction_id,
            confirmed=confirmation,
        )

    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
@pytest.mark.parametrize(
    "location", ["original", "incoming"]
)
def test_changed_data_prevents_abort(
    sandbox, scope, location
):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    root = (
        sandbox / scope
        if location == "original"
        else incoming_root(sandbox, journal, scope)
    )

    name = {
        "program": "VERSION",
        "runtime": "settings",
    }[scope]

    (root / name).write_text("unexpected modification")

    assert_refused(sandbox, journal)


def test_damaged_binding_prevents_abort(sandbox):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    binding_path(
        sandbox, journal
    ).write_bytes(b"invalid binding\n")

    assert_refused(sandbox, journal)


def test_busy_runtime_prevents_abort(sandbox):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    before = snapshot_tree(sandbox)

    with runtime_instance_lock(sandbox / "runtime"):
        with pytest.raises(
            (RuntimeError, ValueError, OSError)
        ):
            abort_prepared(sandbox, journal)

    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


def test_repeated_abort_refused(sandbox):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    abort_prepared(sandbox, journal)

    terminal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert_refused(sandbox, terminal)


@pytest.mark.parametrize(
    "target",
    [
        "prepared",
        "applying",
        "verifying",
        "rolling_back",
        "rolled_back",
        "committed",
        "aborted",
    ],
)
def test_aborted_journal_is_terminal(
    sandbox, target
):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    abort_prepared(sandbox, journal)

    terminal = inspect_restore_journal(
        sandbox / "runtime"
    )

    before = snapshot_tree(sandbox)

    with runtime_instance_lock(sandbox / "runtime"):
        with pytest.raises(
            (RuntimeError, ValueError, OSError)
        ):
            advance_restore_journal(
                sandbox / "runtime",
                terminal,
                target,
            )

    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)



@pytest.mark.parametrize(
    "digest",
    ["", "invalid", "a" * 63, "G" * 64],
)
def test_invalid_abort_evidence_digest(
    sandbox, digest
):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    before = snapshot_tree(sandbox)

    with runtime_instance_lock(sandbox / "runtime"):
        with pytest.raises(ValueError):
            advance_restore_journal(
                sandbox / "runtime",
                journal,
                "aborted",
                abort_evidence_sha256=digest,
            )

    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


@pytest.mark.parametrize(
    "target", ["applying", "rolling_back"]
)
def test_abort_digest_wrong_transition(
    sandbox, target
):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    before = snapshot_tree(sandbox)

    with runtime_instance_lock(sandbox / "runtime"):
        with pytest.raises(ValueError):
            advance_restore_journal(
                sandbox / "runtime",
                journal,
                target,
                abort_evidence_sha256="a" * 64,
            )

    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


def test_abort_evidence_cannot_be_replaced(sandbox):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    abort_prepared(sandbox, journal)

    terminal = inspect_restore_journal(
        sandbox / "runtime"
    )

    before = snapshot_tree(sandbox)

    with runtime_instance_lock(sandbox / "runtime"):
        with pytest.raises(ValueError):
            advance_restore_journal(
                sandbox / "runtime",
                terminal,
                "aborted",
                abort_evidence_sha256="a" * 64,
            )

    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)



from installer.restore_abort_release import (
    release_isolated_aborted_restore,
    RECEIPT,
)

import installer.restore_abort_release as abort_release


def prepare_abort_release(sandbox):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    abort_prepared(sandbox, journal)

    return inspect_restore_journal(
        sandbox / "runtime"
    )


def release_abort(sandbox, journal):
    return release_isolated_aborted_restore(
        sandbox,
        transaction_id=journal.transaction_id,
        confirmed=True,
    )


def test_abort_release_success(sandbox):
    journal = prepare_abort_release(sandbox)

    result = release_abort(sandbox, journal)

    assert result.startup_unlocked
    assert result.evidence_retained
    assert not result.production_authorized

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None

    receipt = (
        sandbox / "control"
        / journal.transaction_id / RECEIPT
    )

    assert decode_restore_journal(
        receipt.read_bytes()
    ) == journal

    assert_original_data(sandbox)

    verify_maintenance_runtime(
        sandbox / "runtime"
    )


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
def test_abort_release_changed_original(
    sandbox, scope
):
    journal = prepare_abort_release(sandbox)

    name = {
        "program": "VERSION",
        "runtime": "settings",
    }[scope]

    (sandbox / scope / name).write_text("changed")

    before = snapshot_tree(sandbox)

    with pytest.raises(
        (RuntimeError, ValueError, OSError)
    ):
        release_abort(sandbox, journal)

    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


def test_abort_release_requires_confirmation(sandbox):
    journal = prepare_abort_release(sandbox)

    before = snapshot_tree(sandbox)

    with pytest.raises(RuntimeError):
        release_isolated_aborted_restore(
            sandbox,
            transaction_id=journal.transaction_id,
        )

    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)


@pytest.mark.parametrize(
    "checkpoint",
    ["before_guard", "after_guard", "before_clear"],
)
def test_abort_release_interrupted(
    sandbox, monkeypatch, checkpoint
):
    journal = prepare_abort_release(sandbox)

    def interrupted(*args, **kwargs):
        raise RuntimeError("Simulated interruption")

    original_guard = abort_release.persist_release_guard

    def after_guard(*args, **kwargs):
        original_guard(*args, **kwargs)
        raise RuntimeError("Simulated interruption")

    with monkeypatch.context() as patch:
        if checkpoint == "before_guard":
            patch.setattr(
                abort_release,
                "persist_release_guard",
                interrupted,
            )
        elif checkpoint == "after_guard":
            patch.setattr(
                abort_release,
                "persist_release_guard",
                after_guard,
            )
        else:
            patch.setattr(
                abort_release,
                "clear_release_guard",
                interrupted,
            )

        with pytest.raises(RuntimeError):
            release_abort(sandbox, journal)

    assert_blocked(sandbox)

    result = release_abort(sandbox, journal)

    assert result.startup_unlocked
    assert_original_data(sandbox)

    verify_maintenance_runtime(
        sandbox / "runtime"
    )


def test_abort_release_damaged_receipt(
    sandbox, monkeypatch
):
    journal = prepare_abort_release(sandbox)

    def interrupted(*args, **kwargs):
        raise RuntimeError("Simulated interruption")

    with monkeypatch.context() as patch:
        patch.setattr(
            abort_release,
            "clear_release_guard",
            interrupted,
        )

        with pytest.raises(RuntimeError):
            release_abort(sandbox, journal)

    receipt = (
        sandbox / "control"
        / journal.transaction_id / RECEIPT
    )

    receipt.write_bytes(b"damaged receipt\n")

    before = snapshot_tree(sandbox)

    with pytest.raises(
        (RuntimeError, ValueError, OSError)
    ):
        release_abort(sandbox, journal)

    assert snapshot_tree(sandbox) == before
    assert_blocked(sandbox)
