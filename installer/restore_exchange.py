"""Internal reversible filesystem exchange primitives.

Not connected to production restore entry points.
The caller must hold exclusive ownership of all directories.
"""

from dataclasses import dataclass
from pathlib import Path
import os
import stat

from installer.restore_mount_guard import (
    require_unmounted_exchange,
)


class RestoreExchangeError(RuntimeError):
    """Filesystem exchange failed."""


class RestoreRollbackError(RestoreExchangeError):
    """Rollback incomplete; recovery remains required."""


@dataclass(frozen=True)
class ExchangeMove:
    source: Path
    destination: Path


def _require(condition, message):
    if not condition:
        raise RestoreExchangeError(message)


def _exists(path):
    return os.path.lexists(path)


def _identity(path):
    info = path.lstat()

    return (
        info.st_dev,
        info.st_ino,
        stat.S_IFMT(info.st_mode),
    )


def _validate_directory(path):
    _require(
        isinstance(path, Path)
        and path.is_absolute()
        and path != Path("/")
        and path.resolve() == path
        and stat.S_ISDIR(path.lstat().st_mode),
        "Unsafe exchange directory.",
    )


def _validate_name(name):
    _require(
        isinstance(name, str)
        and bool(name)
        and name not in {".", ".."}
        and "/" not in name
        and "\\" not in name
        and not any(
            ord(character) < 32
            or ord(character) == 127
            for character in name
        ),
        "Unsafe exchange entry name.",
    )


def _sync_directory(path):
    descriptor = os.open(
        path,
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
    )

    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_move(move):
    _sync_directory(move.source.parent)

    if move.destination.parent != move.source.parent:
        _sync_directory(move.destination.parent)


class ReversibleExchange:
    """Reversible moves within one filesystem.

    This primitive does not authorize production restoration.
    Crash recovery requires a separate persistent move ledger.
    """

    def __init__(self, target, incoming, rollback, *, ledger=None):
        roots = (target, incoming, rollback)

        for root in roots:
            _validate_directory(root)

        for index, root in enumerate(roots):
            for other in roots[index + 1:]:
                _require(
                    root != other
                    and root not in other.parents
                    and other not in root.parents,
                    "Exchange directories overlap.",
                )

        _require(
            len({
                root.stat().st_dev
                for root in roots
            }) == 1,
            "Exchange requires one filesystem.",
        )

        _require(
            not any(rollback.iterdir()),
            "Rollback directory must be empty.",
        )

        self.target = target
        self.incoming = incoming
        self.rollback_root = rollback
        self._roots = roots
        self._identities = tuple(
            _identity(root) for root in roots
        )
        self._moves = []
        self._ledger = ledger
        self._move_identities = []
        self._closed = False

    @property
    def pending_moves(self):
        return tuple(self._moves)

    def _verify_roots(self):
        for root in self._roots:
            _validate_directory(root)

        _require(
            tuple(
                _identity(root)
                for root in self._roots
            ) == self._identities,
            "Exchange directory identity changed.",
        )

    def _move(self, source, destination):
        self._verify_roots()

        _require(
            _exists(source),
            "Exchange source missing.",
        )

        _require(
            not _exists(destination),
            "Exchange destination already exists.",
        )

        identity = _identity(source)

        _require(
            identity[0] == source.parent.stat().st_dev
            and identity[0] == destination.parent.stat().st_dev,
            "Cross-filesystem exchange rejected.",
        )

        move = ExchangeMove(source, destination)

        if self._ledger is not None:
            self._ledger.append(
                "forward_intent",
                source,
                destination,
                identity,
            )

        require_unmounted_exchange(
            source.parent, source.name
        )

        require_unmounted_exchange(
            destination.parent, destination.name
        )

        os.rename(source, destination)

        # Record immediately after rename, before fsync.
        self._moves.append(move)
        self._move_identities.append(identity)

        _require(
            _identity(destination) == identity,
            "Moved entry identity changed.",
        )

        _sync_move(move)

        if self._ledger is not None:
            self._ledger.append(
                "forward_done",
                source,
                destination,
                identity,
            )

    def apply(self, name, operation):
        _require(
            not self._closed,
            "Exchange already closed.",
        )

        try:
            _validate_name(name)

            _require(
                name not in {
                    ".speedy-build-station.lock",
                    ".speedy-runtime-state",
                    ".speedy-restore-journal.json",
                    ".speedy-restore-release-pending",
                    ".venv",
                    ".git",
                    "full-backup-archives",
                },
                "Protected exchange entry.",
            )

            _require(
                operation in {
                    "create", "replace", "remove"
                },
                "Unsupported exchange operation.",
            )

            self._verify_roots()

            target = self.target / name
            incoming = self.incoming / name
            original = self.rollback_root / name

            _require(
                not _exists(original),
                "Rollback entry already exists.",
            )

            if operation == "create":
                _require(
                    not _exists(target)
                    and _exists(incoming),
                    "Invalid create operation.",
                )

            elif operation == "replace":
                _require(
                    _exists(target)
                    and _exists(incoming),
                    "Invalid replace operation.",
                )

            else:
                _require(
                    _exists(target)
                    and not _exists(incoming),
                    "Invalid remove operation.",
                )

            if operation in {"replace", "remove"}:
                self._move(target, original)

            if operation in {"create", "replace"}:
                self._move(incoming, target)

        except BaseException:
            self.rollback()
            raise

    def rollback(self):
        self._verify_roots()

        while self._moves:
            move = self._moves[-1]

            try:
                _require(
                    _exists(move.destination)
                    and not _exists(move.source),
                    "Rollback path conflict.",
                )

                identity = self._move_identities[-1]

                _require(
                    _identity(move.destination) == identity,
                    "Rollback entry identity changed.",
                )

                if self._ledger is not None:
                    self._ledger.append(
                        "reverse_intent",
                        move.source,
                        move.destination,
                        identity,
                    )

                require_unmounted_exchange(
                    (move.destination).parent,
                    (move.destination).name,
                )
                require_unmounted_exchange(
                    (move.source).parent,
                    (move.source).name,
                )

                os.rename(
                    move.destination,
                    move.source,
                )

                _sync_move(move)

                if self._ledger is not None:
                    self._ledger.append(
                        "reverse_done",
                        move.source,
                        move.destination,
                        identity,
                    )

                self._moves.pop()
                self._move_identities.pop()

            except BaseException as exc:
                self._closed = True

                raise RestoreRollbackError(
                    "Rollback incomplete; retain recovery data."
                ) from exc

        self._closed = True

    def __enter__(self):
        _require(
            not self._closed,
            "Exchange already closed.",
        )

        return self

    def __exit__(self, exc_type, exc, traceback):
        # No production commit is exposed.
        # All test exchanges are reverted on context exit.
        if not self._closed:
            self.rollback()

        return False
