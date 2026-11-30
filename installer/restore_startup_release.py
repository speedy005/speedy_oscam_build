"""Controlled startup release for isolated restore tests."""

from contextlib import nullcontext

from installer.restore_release_guard import (
    persist_release_guard,
    verify_release_guard,
    clear_release_guard,
)

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)

from installer.restore_release_receipt import (
    persist_restore_release_receipt,
)
from dataclasses import dataclass
from pathlib import Path

import os
import tempfile

from app.core.restore_guard import (
    RESTORE_JOURNAL,
    require_restore_clear,
)

from installer.download_storage import (
    _open_private_directory,
)

from installer.maintenance_lock import (
    runtime_instance_lock,
)

from installer.restore_journal import (
    inspect_restore_journal,
    _read,
    _persist,
)

from installer.restore_transaction_binding import (
    verify_restore_binding,
    resolve_isolated_restore_exchanges,
)

from installer.restore_completion import (
    _verify_restore_completion_locked,
)


class RestoreStartupReleaseError(RuntimeError):
    """Controlled startup release failed."""


@dataclass(frozen=True)
class RestoreStartupReleaseResult:
    transaction_id: str
    state: str
    binding_sha256: str
    manifest_verified: bool
    journal_removed: bool
    startup_unlocked: bool
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreStartupReleaseError(message)


def release_isolated_restore_startup(
    sandbox,
    *,
    transaction_id,
):
    """Release only the restore marker in a test sandbox."""

    try:
        _require(
            isinstance(sandbox, Path)
            and sandbox.is_absolute()
            and sandbox.resolve() == sandbox
            and sandbox.is_dir()
            and sandbox.parent
            == Path(tempfile.gettempdir()).resolve()
            and sandbox.name.startswith(
                "speedy-restore-integration-"
            ),
            "Isolated restore sandbox required.",
        )

        program = sandbox / "program"
        runtime = sandbox / "runtime"

        with runtime_instance_lock(
            runtime, create=True
        ):
            require_process_evidence_clear(runtime)

            journal = inspect_restore_journal(
                runtime
            )

            _require(
                journal is not None
                and journal.transaction_id
                == transaction_id,
                "Restore journal mismatch.",
            )

            _require(
                journal.state in {
                    "committed", "rolled_back"
                },
                "Terminal restore state required.",
            )

            control = (
                sandbox / "control"
                / journal.transaction_id
            )

            exchanges = resolve_isolated_restore_exchanges(
                sandbox,
                transaction_id,
                journal.binding_sha256,
            )

            binding = verify_restore_binding(
                control,
                transaction_id,
                exchanges,
            )

            _require(
                journal.binding_sha256 == binding,
                "Persistent binding anchor mismatch.",
            )

            directory = _open_private_directory(
                runtime
            )

            try:
                before = os.stat(
                    RESTORE_JOURNAL,
                    dir_fd=directory,
                    follow_symlinks=False,
                )

                result = (
                    _verify_restore_completion_locked(
                        program,
                        runtime,
                        control,
                        exchanges,
                        transaction_id=transaction_id,
                        lock_context=nullcontext(),
                    )
                )

                _require(
                    result.transaction_id
                    == transaction_id
                    and result.state == journal.state
                    and result.manifest_verified
                    and result.ledger_verified,
                    "Completion verification failed.",
                )

                _require(
                    verify_restore_binding(
                        control,
                        transaction_id,
                        exchanges,
                    ) == binding,
                    "Transaction binding changed.",
                )

                _require(
                    _read(directory) == journal
                    and inspect_restore_journal(
                        runtime
                    ) == journal,
                    "Restore journal changed.",
                )

                current = os.stat(
                    RESTORE_JOURNAL,
                    dir_fd=directory,
                    follow_symlinks=False,
                )

                def identity(info):
                    return (
                        info.st_dev,
                        info.st_ino,
                        info.st_mode,
                        info.st_uid,
                        info.st_nlink,
                        info.st_size,
                        info.st_mtime_ns,
                        info.st_ctime_ns,
                    )

                _require(
                    identity(before)
                    == identity(current),
                    "Restore journal identity changed.",
                )

                opened = os.fstat(directory)
                live = runtime.lstat()

                _require(
                    (opened.st_dev, opened.st_ino)
                    == (live.st_dev, live.st_ino),
                    "Runtime directory changed.",
                )

                require_process_evidence_clear(runtime)

                persist_restore_release_receipt(
                    control,
                    journal,
                    binding,
                    result.manifest_sha256,
                )

                _require(
                    verify_restore_binding(
                        control,
                        transaction_id,
                        exchanges,
                    ) == binding,
                    "Transaction binding changed.",
                )

                require_process_evidence_clear(runtime)

                _require(
                    _read(directory) == journal,
                    "Restore journal changed before release.",
                )

                _require(
                    identity(os.stat(
                        RESTORE_JOURNAL,
                        dir_fd=directory,
                        follow_symlinks=False,
                    )) == identity(before),
                    "Restore journal identity changed.",
                )

                guard_identity = persist_release_guard(
                    directory, transaction_id
                )

                _require(
                    verify_release_guard(
                        directory, transaction_id
                    ) == guard_identity,
                    "Persistent release guard changed.",
                )

                _require(
                    _read(directory) == journal,
                    "Restore journal changed.",
                )

                _require(
                    verify_restore_binding(
                        control,
                        transaction_id,
                        exchanges,
                    ) == journal.binding_sha256,
                    "Persistent binding anchor changed.",
                )

                _require(
                    identity(os.stat(
                        RESTORE_JOURNAL,
                        dir_fd=directory,
                        follow_symlinks=False,
                    )) == identity(before),
                    "Restore journal identity changed.",
                )

                os.unlink(
                    RESTORE_JOURNAL,
                    dir_fd=directory,
                )

                try:
                    os.fsync(directory)

                except OSError as exc:
                    try:
                        _persist(
                            directory, journal, None
                        )

                    except Exception as recovery_exc:
                        raise RestoreStartupReleaseError(
                            "Release persistence failed; "
                            "journal recovery also failed."
                        ) from recovery_exc

                    raise RestoreStartupReleaseError(
                        "Release persistence failed; "
                        "restore journal reinstated."
                    ) from exc

                _require(
                    inspect_restore_journal(runtime)
                    is None,
                    "Restore marker still present.",
                )

                clear_release_guard(
                    directory,
                    transaction_id,
                    guard_identity,
                )

                require_restore_clear(directory)

            finally:
                os.close(directory)

            return RestoreStartupReleaseResult(
                transaction_id=transaction_id,
                state=journal.state,
                binding_sha256=binding,
                manifest_verified=True,
                journal_removed=True,
                startup_unlocked=True,
            )

    except RestoreStartupReleaseError:
        raise

    except (
        OSError,
        ValueError,
        RuntimeError,
        TypeError,
        AttributeError,
    ) as exc:
        raise RestoreStartupReleaseError(
            "Isolated startup release failed."
        ) from exc
