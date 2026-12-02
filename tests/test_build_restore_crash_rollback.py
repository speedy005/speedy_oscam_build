"""Crash rollback initiation and recovery regression tests."""

from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys

import pytest

from installer.restore_crash_rollback import (
    initiate_isolated_crash_rollback,
    recover_isolated_interrupted_restore,
    RestoreCrashRollbackError,
)

from installer.restore_dynamic_recovery import (
    verify_isolated_dynamic_completion,
    release_isolated_dynamic_completion,
)

from installer.restore_journal import inspect_restore_journal

from installer.maintenance_lock import runtime_instance_lock

from installer.maintenance_integration import (
    verify_maintenance_runtime,
)


CHILD = """
from pathlib import Path
import os
import sys

import installer.restore_transaction_flow as flow

from installer.restore_coordinated_integration import (
    run_coordinated_isolated_restore,
)

sandbox = Path(sys.argv[1])
checkpoint = sys.argv[2]

original_advance = flow.advance_restore_journal


def advance(*args, **kwargs):
    result = original_advance(*args, **kwargs)

    if result.state == checkpoint:
        os._exit(91)

    return result


flow.advance_restore_journal = advance

run_coordinated_isolated_restore(sandbox)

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


def crash(sandbox, checkpoint):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            CHILD,
            str(sandbox),
            checkpoint,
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

    assert journal.state == checkpoint
    assert journal.binding_sha256 is not None

    return journal


def assert_original(sandbox):
    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "old"


@pytest.mark.parametrize(
    "checkpoint", ["applying", "verifying"]
)
def test_persistent_rollback_intent(
    sandbox, checkpoint
):
    journal = crash(sandbox, checkpoint)

    updated = initiate_isolated_crash_rollback(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert updated.state == "rolling_back"

    assert (
        updated.binding_sha256
        == journal.binding_sha256
    )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == updated


@pytest.mark.parametrize(
    "checkpoint", ["applying", "verifying"]
)
def test_complete_crash_rollback(
    sandbox, checkpoint
):
    journal = crash(sandbox, checkpoint)

    result = recover_isolated_interrupted_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.ledger_clear
    assert result.manifest_verified
    assert not result.production_authorized

    assert_original(sandbox)

    assert inspect_restore_journal(
        sandbox / "runtime"
    ).state == "rolled_back"


@pytest.mark.parametrize(
    "checkpoint", ["applying", "verifying"]
)
def test_startup_remains_blocked(
    sandbox, checkpoint
):
    journal = crash(sandbox, checkpoint)

    recover_isolated_interrupted_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    with pytest.raises((RuntimeError, ValueError)):
        verify_maintenance_runtime(
            sandbox / "runtime"
        )


@pytest.mark.parametrize(
    "checkpoint", ["applying", "verifying"]
)
def test_verified_release_after_rollback(
    sandbox, checkpoint
):
    journal = crash(sandbox, checkpoint)

    recover_isolated_interrupted_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    verified = verify_isolated_dynamic_completion(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert verified.manifest_verified
    assert verified.ledger_verified

    released = release_isolated_dynamic_completion(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert released.startup_unlocked
    assert released.state == "rolled_back"

    assert_original(sandbox)


def test_repeated_intent_is_idempotent(sandbox):
    journal = crash(sandbox, "applying")

    first = initiate_isolated_crash_rollback(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    second = initiate_isolated_crash_rollback(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert first == second


def test_committed_transaction_rejected(sandbox):
    journal = crash(sandbox, "committed")

    with pytest.raises(RestoreCrashRollbackError):
        initiate_isolated_crash_rollback(
            sandbox,
            transaction_id=journal.transaction_id,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal


def test_busy_runtime_rejected(sandbox):
    journal = crash(sandbox, "applying")

    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        with pytest.raises(RuntimeError):
            initiate_isolated_crash_rollback(
                sandbox,
                transaction_id=journal.transaction_id,
            )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal


def test_damaged_binding_rejected(sandbox):
    journal = crash(sandbox, "verifying")

    binding = (
        sandbox / "control"
        / journal.transaction_id
        / "restore-binding.json"
    )

    binding.write_bytes(b"damaged evidence")

    with pytest.raises((RuntimeError, ValueError)):
        initiate_isolated_crash_rollback(
            sandbox,
            transaction_id=journal.transaction_id,
        )

    assert binding.read_bytes() == b"damaged evidence"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal


def test_recovery_after_persisted_intent(sandbox):
    journal = crash(sandbox, "verifying")

    initiate_isolated_crash_rollback(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    result = recover_isolated_interrupted_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.ledger_clear
    assert result.manifest_verified

    assert_original(sandbox)


def test_wrong_transaction_rejected(sandbox):
    journal = crash(sandbox, "applying")

    with pytest.raises((RuntimeError, ValueError)):
        initiate_isolated_crash_rollback(
            sandbox,
            transaction_id="0" * 32,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal
