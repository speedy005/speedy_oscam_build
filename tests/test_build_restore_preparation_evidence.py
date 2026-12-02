"""Complete prepared restore evidence regression."""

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

def diagnose(sandbox, journal):
    before = snapshot_tree(sandbox)

    result = diagnose_isolated_prepared_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert snapshot_tree(sandbox) == before

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal

    assert not result.binding_anchored
    assert not result.recovery_authorized
    assert not result.startup_unlocked
    assert not result.production_authorized

    assert_blocked(sandbox)

    return result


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


def test_complete_preparation_evidence(sandbox):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    result = diagnose(sandbox, journal)

    assert result.status == "binding_unanchored"
    assert result.original_manifest_verified
    assert result.binding_content_verified
    assert result.incoming_manifest_verified
    assert result.preparation_evidence_complete
    assert result.empty_ledgers_verified

    assert not result.binding_anchored
    assert not result.recovery_authorized
    assert not result.startup_unlocked


@pytest.mark.parametrize(
    "checkpoint",
    ["after_journal", "before_binding"],
)
def test_incomplete_preparation_evidence(
    sandbox, checkpoint
):
    journal = crash_prepared(
        sandbox, checkpoint
    )

    result = diagnose(sandbox, journal)

    assert not result.incoming_manifest_verified
    assert not result.preparation_evidence_complete


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
@pytest.mark.parametrize(
    "damage",
    [
        "modified_content",
        "missing_file",
        "additional_file",
        "additional_directory",
        "changed_permissions",
        "replaced_with_symlink",
        "unexpected_cache",
    ],
)
def test_damaged_incoming_manifest(
    sandbox, scope, damage
):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    root = incoming_root(
        sandbox, journal, scope
    )

    name = {
        "program": "VERSION",
        "runtime": "settings",
    }[scope]

    path = root / name

    assert path.is_file()

    if damage == "modified_content":
        path.write_text("bad")

    elif damage == "missing_file":
        path.unlink()

    elif damage == "additional_file":
        (root / "unexpected-file").write_text(
            "retain evidence"
        )

    elif damage == "additional_directory":
        (root / "unexpected-directory").mkdir()

    elif damage == "changed_permissions":
        mode = path.stat().st_mode & 0o777

        path.chmod(mode ^ 0o100)

    elif damage == "replaced_with_symlink":
        path.unlink()
        path.symlink_to("missing-target")

    elif damage == "unexpected_cache":
        cache = root / "__pycache__"
        cache.mkdir()
        (cache / "unexpected.pyc").write_bytes(
            b"unexpected cache"
        )

    else:
        pytest.fail(f"Unknown damage: {damage}")

    result = diagnose(sandbox, journal)

    assert result.status == "manual_recovery_required"
    assert result.original_manifest_verified
    assert not result.incoming_manifest_verified
    assert not result.preparation_evidence_complete
    assert not result.recovery_authorized
    assert not result.startup_unlocked

    assert_original_data(sandbox)


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
def test_repaired_incoming_manifest(
    sandbox, scope
):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    root = incoming_root(
        sandbox, journal, scope
    )

    name = {
        "program": "VERSION",
        "runtime": "settings",
    }[scope]

    path = root / name

    original = path.read_bytes()

    path.write_bytes(b"bad")

    failed = diagnose(sandbox, journal)

    assert not failed.preparation_evidence_complete

    path.write_bytes(original)

    restored = diagnose(sandbox, journal)

    assert restored.status == "binding_unanchored"
    assert restored.incoming_manifest_verified
    assert restored.preparation_evidence_complete
    assert not restored.recovery_authorized

    assert_original_data(sandbox)


def test_complete_evidence_repeatable(sandbox):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    first = diagnose(sandbox, journal)
    second = diagnose(sandbox, journal)

    assert first == second
    assert first.preparation_evidence_complete


def test_changed_original_blocks_complete_evidence(
    sandbox
):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    (sandbox / "runtime" / "settings").write_text(
        "unexpected original modification"
    )

    result = diagnose(sandbox, journal)

    assert result.status == "manual_recovery_required"
    assert not result.original_manifest_verified
    assert not result.preparation_evidence_complete
    assert not result.recovery_authorized
