"""Process interruption before persistent restore binding."""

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


@pytest.mark.parametrize("checkpoint", CHECKPOINTS)
def test_prepared_crash_preserves_original_data(
    sandbox, checkpoint
):
    journal = crash_prepared(sandbox, checkpoint)

    assert_original_data(sandbox)

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal

    assert_blocked(sandbox)


@pytest.mark.parametrize("checkpoint", CHECKPOINTS)
def test_prepared_crash_releases_kernel_lock(
    sandbox, checkpoint
):
    journal = crash_prepared(sandbox, checkpoint)

    with runtime_instance_lock(
        sandbox / "runtime"
    ):
        assert_original_data(sandbox)

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal

    assert_blocked(sandbox)


@pytest.mark.parametrize("checkpoint", CHECKPOINTS)
@pytest.mark.parametrize(
    "operation",
    [
        initiate_isolated_crash_rollback,
        recover_isolated_interrupted_restore,
        recover_isolated_dynamic_rollback,
        verify_isolated_dynamic_completion,
        release_isolated_dynamic_completion,
    ],
)
def test_unbound_prepared_state_rejects_operations(
    sandbox, checkpoint, operation
):
    journal = crash_prepared(sandbox, checkpoint)

    before = snapshot_tree(sandbox)

    for _ in range(2):
        with pytest.raises(
            (RuntimeError, ValueError, OSError)
        ):
            operation(
                sandbox,
                transaction_id=journal.transaction_id,
            )

        assert snapshot_tree(sandbox) == before

        assert inspect_restore_journal(
            sandbox / "runtime"
        ) == journal

        assert_original_data(sandbox)

        assert_blocked(sandbox)


@pytest.mark.parametrize("checkpoint", CHECKPOINTS)
def test_prepared_crash_blocks_new_transaction(
    sandbox, checkpoint
):
    journal = crash_prepared(sandbox, checkpoint)

    before = snapshot_tree(sandbox)

    with pytest.raises(
        (RuntimeError, ValueError, OSError)
    ):
        run_coordinated_isolated_restore(sandbox)

    assert snapshot_tree(sandbox) == before

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal

    assert_original_data(sandbox)

    assert_blocked(sandbox)


@pytest.mark.parametrize("checkpoint", CHECKPOINTS)
def test_prepared_binding_evidence_preserved(
    sandbox, checkpoint
):
    journal = crash_prepared(sandbox, checkpoint)

    control = (
        sandbox / "control" / journal.transaction_id
    )

    binding = control / "restore-binding.json"

    if checkpoint == "after_binding":
        assert binding.is_file()
        assert binding.stat().st_size > 0

    else:
        assert not binding.exists()

    before = snapshot_tree(sandbox)

    with pytest.raises(
        (RuntimeError, ValueError, OSError)
    ):
        recover_isolated_interrupted_restore(
            sandbox,
            transaction_id=journal.transaction_id,
        )

    assert snapshot_tree(sandbox) == before

    assert inspect_restore_journal(
        sandbox / "runtime"
    ) == journal

    assert_blocked(sandbox)
