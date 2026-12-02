"""Abrupt termination during individual restore moves."""

from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys

import pytest

from installer.restore_journal import inspect_restore_journal

from installer.restore_crash_rollback import (
    recover_isolated_interrupted_restore,
)

from installer.restore_dynamic_recovery import (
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


def assert_original(sandbox):
    assert (
        sandbox / "program" / "VERSION"
    ).read_text() == "old"

    assert (
        sandbox / "runtime" / "settings"
    ).read_text() == "old"


def assert_blocked(sandbox):
    with pytest.raises((RuntimeError, ValueError)):
        verify_maintenance_runtime(
            sandbox / "runtime"
        )


def recover(sandbox, journal):
    result = recover_isolated_interrupted_restore(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.manifest_verified
    assert result.ledger_clear
    assert not result.startup_unlocked
    assert not result.production_authorized

    assert_original(sandbox)

    terminal = inspect_restore_journal(
        sandbox / "runtime"
    )

    assert terminal.state == "rolled_back"
    assert terminal.transaction_id == journal.transaction_id

    assert (
        terminal.binding_sha256
        == journal.binding_sha256
    )

    assert_blocked(sandbox)

    return result


@pytest.mark.parametrize("position", ["before", "after"])
@pytest.mark.parametrize("selected_move", [1, 2, 3, 4])
def test_forward_move_crash_recovery(
    sandbox, position, selected_move
):
    journal = crash(
        sandbox,
        "forward",
        position,
        selected_move,
    )

    assert journal.state == "applying"

    assert_blocked(sandbox)

    recover(sandbox, journal)


@pytest.mark.parametrize("position", ["before", "after"])
@pytest.mark.parametrize("selected_move", [1, 2, 3, 4])
def test_reverse_move_crash_recovery(
    sandbox, position, selected_move
):
    journal = crash(
        sandbox,
        "forward",
        "after",
        4,
    )

    interrupted = crash(
        sandbox,
        "reverse",
        position,
        selected_move,
        journal.transaction_id,
    )

    assert interrupted.state == "rolling_back"

    assert (
        interrupted.binding_sha256
        == journal.binding_sha256
    )

    assert_blocked(sandbox)

    recover(sandbox, interrupted)


@pytest.mark.parametrize("position", ["before", "after"])
def test_kernel_releases_lock_after_move_crash(
    sandbox, position
):
    crash(sandbox, "forward", position)

    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        pass


@pytest.mark.parametrize("position", ["before", "after"])
def test_verified_completion_after_move_crash(
    sandbox, position
):
    journal = crash(
        sandbox,
        "forward",
        position,
        2,
    )

    recover(sandbox, journal)

    result = verify_isolated_dynamic_completion(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.manifest_verified
    assert result.ledger_verified
    assert not result.startup_unlocked


@pytest.mark.parametrize("position", ["before", "after"])
def test_release_after_move_crash(
    sandbox, position
):
    journal = crash(
        sandbox,
        "forward",
        position,
        4,
    )

    recover(sandbox, journal)

    result = release_isolated_dynamic_completion(
        sandbox,
        transaction_id=journal.transaction_id,
    )

    assert result.startup_unlocked
    assert result.state == "rolled_back"

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) is None

    assert_original(sandbox)


@pytest.mark.parametrize("position", ["before", "after"])
def test_release_before_recovery_rejected(
    sandbox, position
):
    journal = crash(
        sandbox,
        "forward",
        position,
        2,
    )

    with pytest.raises((RuntimeError, ValueError)):
        release_isolated_dynamic_completion(
            sandbox,
            transaction_id=journal.transaction_id,
        )

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal

    assert_blocked(sandbox)
