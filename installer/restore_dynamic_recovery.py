"""Persistent recovery of isolated dynamic restore transactions."""

from pathlib import Path
import os
import re
import stat
import tempfile

from installer.restore_journal import inspect_restore_journal

from installer.restore_transaction_binding import (
    resolve_isolated_restore_exchanges,
)

from installer.restore_bound_recovery import (
    finalize_bound_restore_rollback,
    verify_bound_restore_completion,
)

from installer.restore_startup_release import (
    release_isolated_restore_startup,
)


class RestoreDynamicRecoveryError(RuntimeError):
    """Dynamic restore recovery cannot safely proceed."""


def _require(condition, message):
    if not condition:
        raise RestoreDynamicRecoveryError(message)


def _resolve(sandbox, transaction_id):
    _require(
        isinstance(sandbox, Path)
        and sandbox.is_absolute()
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent
        == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith(
            "speedy-restore-integration-"
        ),
        "Dedicated isolated fixture required.",
    )

    info = sandbox.lstat()

    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "Private isolated fixture required.",
    )

    _require(
        isinstance(transaction_id, str)
        and re.fullmatch(
            r"[0-9a-f]{32}", transaction_id
        ) is not None,
        "Invalid transaction identifier.",
    )

    program = sandbox / "program"
    runtime = sandbox / "runtime"

    journal = inspect_restore_journal(runtime)

    _require(
        journal is not None
        and journal.transaction_id == transaction_id
        and journal.binding_sha256 is not None,
        "Persistent restore evidence required.",
    )

    control = sandbox / "control" / transaction_id

    exchanges = resolve_isolated_restore_exchanges(
        sandbox,
        transaction_id,
        journal.binding_sha256,
    )

    _require(
        inspect_restore_journal(runtime) == journal,
        "Restore journal changed during resolution.",
    )

    return journal, (
        program,
        runtime,
        control,
        exchanges,
    )


def recover_isolated_dynamic_rollback(
    sandbox, *, transaction_id, reservation=None
):
    """Finalize an existing persistent rollback."""

    journal, evidence = _resolve(
        sandbox, transaction_id
    )

    _require(
        journal.state == "rolling_back",
        "Persistent rolling_back state required.",
    )

    result = finalize_bound_restore_rollback(
        *evidence,
        transaction_id=transaction_id,
        reservation=reservation,
    )

    terminal = inspect_restore_journal(
        sandbox / "runtime"
    )

    _require(
        terminal is not None
        and terminal.transaction_id == transaction_id
        and terminal.state == "rolled_back"
        and terminal.binding_sha256
        == journal.binding_sha256,
        "Rollback terminal evidence unavailable.",
    )

    return result


def verify_isolated_dynamic_completion(
    sandbox, *, transaction_id
):
    """Verify terminal content using persistent exchange paths."""

    journal, evidence = _resolve(
        sandbox, transaction_id
    )

    _require(
        journal.state in {"committed", "rolled_back"},
        "Terminal restore state required.",
    )

    return verify_bound_restore_completion(
        *evidence,
        transaction_id=transaction_id,
    )


def release_isolated_dynamic_completion(
    sandbox, *, transaction_id
):
    """Release only after independent terminal verification."""

    verify_isolated_dynamic_completion(
        sandbox,
        transaction_id=transaction_id,
    )

    return release_isolated_restore_startup(
        sandbox,
        transaction_id=transaction_id,
    )
