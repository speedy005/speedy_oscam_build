"""Abrupt process termination during isolated restore."""

from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys

import pytest

from installer.restore_journal import inspect_restore_journal
from installer.restore_transaction_binding import (
    resolve_isolated_restore_exchanges,
)
from installer.restore_dynamic_recovery import (
    recover_isolated_dynamic_rollback,
    verify_isolated_dynamic_completion,
    release_isolated_dynamic_completion,
)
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


def progress(phase, current, total):
    if checkpoint == "transfer":
        if phase == "restore_staging_transfer":
            os._exit(91)

    if checkpoint == "applying":
        if phase == "restore_applying":
            os._exit(91)

    if checkpoint == "rolling_back":
        if phase == "restore_applying":
            raise RuntimeError("Injected rollback request")


if checkpoint == "rolling_back":
    def interrupted_rollback(*args, **kwargs):
        os._exit(91)

    flow.resume_restore_rollback = interrupted_rollback


result = run_coordinated_isolated_restore(
    sandbox,
    progress=progress,
)

if checkpoint == "committed":
    os._exit(91)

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

    return inspect_restore_journal(
        sandbox / "runtime"
    )


def assert_original_content(sandbox):
    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "old"


def assert_startup_blocked(sandbox):
    with pytest.raises((RuntimeError, ValueError)):
        verify_maintenance_runtime(
            sandbox / "runtime"
        )


def test_transfer_crash_preserves_targets(sandbox):
    journal = crash(sandbox, "transfer")

    assert journal is None

    assert_original_content(sandbox)


def test_transfer_crash_retains_staging(sandbox):
    crash(sandbox, "transfer")

    assert list(
        sandbox.glob(".speedy-restore-program-*")
    )

    assert list(
        sandbox.glob(".speedy-restore-runtime-*")
    )


def test_applying_crash_retains_journal(sandbox):
    journal = crash(sandbox, "applying")

    assert journal is not None
    assert journal.state == "applying"
    assert journal.binding_sha256 is not None


@pytest.mark.parametrize(
    "checkpoint",
    ["applying", "rolling_back", "committed"],
)
def test_crash_blocks_maintenance(sandbox, checkpoint):
    crash(sandbox, checkpoint)

    assert_startup_blocked(sandbox)


@pytest.mark.parametrize(
    "checkpoint",
    ["transfer", "applying", "rolling_back", "committed"],
)
def test_kernel_releases_runtime_lock(
    sandbox, checkpoint
):
    crash(sandbox, checkpoint)

    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        pass


@pytest.mark.parametrize(
    "checkpoint",
    ["applying", "rolling_back", "committed"],
)
def test_persistent_exchange_resolution(
    sandbox, checkpoint
):
    journal = crash(sandbox, checkpoint)

    exchanges = resolve_isolated_restore_exchanges(
        sandbox,
        journal.transaction_id,
        journal.binding_sha256,
    )

    assert len(exchanges) == 2

    for ledger, target, incoming, rollback in exchanges:
        assert ledger.is_dir()
        assert target.is_dir()
        assert incoming.is_dir()
        assert rollback.is_dir()

        assert incoming.parent == rollback.parent
        assert incoming.parent.parent == sandbox

        assert incoming.name == "incoming"
        assert rollback.name == "rollback"


def test_rollback_after_process_crash(sandbox):
    journal = crash(sandbox, "rolling_back")

    assert journal.state == "rolling_back"

    result = recover_isolated_dynamic_rollback(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.ledger_clear
    assert result.manifest_verified

    assert_original_content(sandbox)

    terminal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert terminal.state == "rolled_back"


def test_rollback_release_after_process_crash(sandbox):
    journal = crash(sandbox, "rolling_back")

    recover_isolated_dynamic_rollback(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    result = release_isolated_dynamic_completion(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.startup_unlocked
    assert result.state == "rolled_back"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None

    assert_original_content(sandbox)


def test_committed_crash_completion(sandbox):
    journal = crash(sandbox, "committed")

    assert journal.state == "committed"

    result = verify_isolated_dynamic_completion(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.manifest_verified
    assert result.ledger_verified

    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "new"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "new"


def test_committed_crash_release(sandbox):
    journal = crash(sandbox, "committed")

    result = release_isolated_dynamic_completion(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.startup_unlocked
    assert result.state == "committed"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None


def test_applying_crash_cannot_be_released(sandbox):
    journal = crash(sandbox, "applying")

    with pytest.raises((RuntimeError, ValueError)):
        release_isolated_dynamic_completion(
            sandbox,
            transaction_id=journal.transaction_id,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal

    assert_startup_blocked(sandbox)
