"""Read-only diagnosis of interrupted restore moves."""

from dataclasses import dataclass
from pathlib import Path
import os
import stat

from installer.restore_move_ledger import (
    inspect_move_ledger,
    _validate_sequence,
)


class RestoreMoveRecoveryError(RuntimeError):
    """Restore move evidence cannot safely be interpreted."""


@dataclass(frozen=True)
class MoveRecoveryStatus:
    status: str
    pending_phase: str | None
    completed_moves: int
    recovery_required: bool
    source_present: bool = False
    destination_present: bool = False
    read_only: bool = True
    recovery_authorized: bool = False
    production_modified: bool = False


def _identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None

    return (
        info.st_dev,
        info.st_ino,
        stat.S_IFMT(info.st_mode),
    )


def _validate_roots(roots):
    if len(roots) != 3:
        raise RestoreMoveRecoveryError(
            "Exactly three exchange roots required."
        )

    for root in roots:
        if (
            not isinstance(root, Path)
            or not root.is_absolute()
            or root == Path("/")
            or root.resolve() != root
            or not stat.S_ISDIR(root.lstat().st_mode)
        ):
            raise RestoreMoveRecoveryError(
                "Unsafe recovery root."
            )

    for index, root in enumerate(roots):
        for other in roots[index + 1:]:
            if (
                root == other
                or root in other.parents
                or other in root.parents
            ):
                raise RestoreMoveRecoveryError(
                    "Recovery roots overlap."
                )

    if len({root.stat().st_dev for root in roots}) != 1:
        raise RestoreMoveRecoveryError(
            "Recovery roots span filesystems."
        )


def _validate_move(move, roots):
    source, destination, identity = move

    source = Path(source)
    destination = Path(destination)

    target, incoming, rollback = roots

    allowed = {
        (target, rollback),
        (incoming, target),
    }

    if (
        (source.parent, destination.parent) not in allowed
        or source.name != destination.name
        or source.name in {
            ".speedy-build-station.lock",
            ".speedy-runtime-state",
            ".speedy-restore-journal.json",
            ".speedy-restore-release-pending",
            ".venv",
            ".git",
            "full-backup-archives",
        }
    ):
        raise RestoreMoveRecoveryError(
            "Move outside authorized exchange paths."
        )

    if identity[0] != source.parent.stat().st_dev:
        raise RestoreMoveRecoveryError(
            "Recorded device identity mismatch."
        )

    return source, destination, identity


def diagnose_restore_moves(
    control_root,
    target,
    incoming,
    rollback,
):
    """Inspect interrupted moves without changing any files."""

    roots = (target, incoming, rollback)

    try:
        _validate_roots(roots)

        records = inspect_move_ledger(control_root)

        for record in records:
            _validate_move(
                (
                    record["source"],
                    record["destination"],
                    tuple(record["identity"]),
                ),
                roots,
            )

        pending, completed = _validate_sequence(records)

        if pending is None:
            return MoveRecoveryStatus(
                status=(
                    "rollback_required"
                    if completed else "no_pending_moves"
                ),
                pending_phase=None,
                completed_moves=len(completed),
                recovery_required=bool(completed),
            )

        phase, move = pending

        source, destination, expected = _validate_move(
            move, roots
        )

        source_identity = _identity(source)
        destination_identity = _identity(destination)

        if (
            source_identity == expected
            and destination_identity is None
        ):
            location = "source"

        elif (
            destination_identity == expected
            and source_identity is None
        ):
            location = "destination"

        else:
            location = "ambiguous"

        if location == "ambiguous":
            status = "manual_recovery_required"

        elif phase == "forward":
            status = (
                "forward_not_applied"
                if location == "source"
                else "forward_applied"
            )

        else:
            status = (
                "reverse_applied"
                if location == "source"
                else "reverse_not_applied"
            )

        if inspect_move_ledger(control_root) != records:
            raise RestoreMoveRecoveryError(
                "Recovery evidence changed."
            )

        if (
            _identity(source) != source_identity
            or _identity(destination) != destination_identity
        ):
            raise RestoreMoveRecoveryError(
                "Recovery paths changed."
            )

        return MoveRecoveryStatus(
            status=status,
            pending_phase=phase,
            completed_moves=len(completed),
            recovery_required=True,
            source_present=source_identity is not None,
            destination_present=(
                destination_identity is not None
            ),
        )

    except RestoreMoveRecoveryError:
        raise

    except (
        OSError,
        ValueError,
        TypeError,
        RuntimeError,
    ) as exc:
        raise RestoreMoveRecoveryError(
            "Restore recovery evidence unavailable."
        ) from exc
