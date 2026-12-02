"""Unanchored binding content verification regression."""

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


def test_valid_unanchored_binding_content(sandbox):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    result = diagnose(sandbox, journal)

    assert result.status == "binding_unanchored"
    assert result.binding_present
    assert result.binding_content_verified
    assert result.original_manifest_verified
    assert result.empty_ledgers_verified
    assert result.ledger_count == 2


@pytest.mark.parametrize(
    "checkpoint",
    ["after_journal", "before_binding"],
)
def test_missing_binding_not_content_verified(
    sandbox, checkpoint
):
    journal = crash_prepared(sandbox, checkpoint)

    result = diagnose(sandbox, journal)

    assert not result.binding_present
    assert not result.binding_content_verified


@pytest.mark.parametrize(
    "damage",
    [
        "invalid_json",
        "truncated",
        "appended_garbage",
        "invalid_checksum",
    ],
)
def test_corrupt_binding_content(sandbox, damage):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    binding = binding_path(sandbox, journal)

    original = binding.read_bytes()

    if damage == "invalid_json":
        binding.write_bytes(b"invalid JSON\n")

    elif damage == "truncated":
        binding.write_bytes(original[:-10])

    elif damage == "appended_garbage":
        binding.write_bytes(original + b"garbage\n")

    elif damage == "invalid_checksum":
        envelope = json.loads(original)

        envelope["sha256"] = "0" * 64

        binding.write_text(
            json.dumps(envelope) + "\n"
        )

    result = diagnose(sandbox, journal)

    assert result.status == "manual_recovery_required"
    assert not result.binding_content_verified
    assert result.original_manifest_verified


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
@pytest.mark.parametrize(
    "field",
    ["device", "inode", "owner", "mode", "path"],
)
def test_rehashed_binding_identity_manipulation(
    sandbox, scope, field
):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    binding = binding_path(sandbox, journal)

    document = json.loads(
        binding.read_bytes()
    )["document"]

    selected = [
        group
        for group in document["exchanges"]
        if Path(group["target"]["path"]).name == scope
    ]

    assert len(selected) == 1

    identity = selected[0]["target"]

    if field == "path":
        identity[field] = str(
            sandbox / "unexpected-target"
        )

    elif field == "mode":
        identity[field] = 0o755

    else:
        identity[field] += 1

    # Generate a valid checksum for invalid evidence.
    binding.write_bytes(
        encode_binding(document)
    )

    result = diagnose(sandbox, journal)

    assert result.status == "manual_recovery_required"
    assert not result.binding_content_verified


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
def test_unexpected_prepared_rollback_entry(
    sandbox, scope
):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    binding = binding_path(sandbox, journal)

    digest = hashlib.sha256(
        binding.read_bytes()
    ).hexdigest()

    exchanges = resolve_isolated_restore_exchanges(
        sandbox,
        journal.transaction_id,
        digest,
    )

    for ledger_root, target, incoming, rollback in exchanges:
        if target.name == scope:
            unexpected = rollback / "unexpected-entry"
            unexpected.write_text("retain evidence")

    result = diagnose(sandbox, journal)

    assert result.status == "manual_recovery_required"
    assert not result.binding_content_verified

    assert unexpected.read_text() == "retain evidence"


@pytest.mark.parametrize(
    "scope", ["program", "runtime"]
)
@pytest.mark.parametrize(
    "checkpoint",
    ["before_binding", "after_binding"],
)
def test_unexpected_ledger_directory_entry(
    sandbox, scope, checkpoint
):
    journal = crash_prepared(sandbox, checkpoint)

    unexpected = (
        sandbox
        / "control"
        / journal.transaction_id
        / scope
        / "unexpected-entry"
    )

    unexpected.write_text("retain evidence")

    result = diagnose(sandbox, journal)

    assert result.status == "manual_recovery_required"
    assert not result.binding_content_verified

    assert unexpected.read_text() == "retain evidence"


def test_restored_binding_content_diagnosis(sandbox):
    journal = crash_prepared(
        sandbox, "after_binding"
    )

    binding = binding_path(sandbox, journal)

    original = binding.read_bytes()

    binding.write_bytes(b"damaged binding\n")

    failed = diagnose(sandbox, journal)

    assert failed.status == "manual_recovery_required"

    binding.write_bytes(original)

    restored = diagnose(sandbox, journal)

    assert restored.status == "binding_unanchored"
    assert restored.binding_content_verified
    assert not restored.recovery_authorized

    assert_original_data(sandbox)
