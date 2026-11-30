"""Durable write-ahead records for reversible restore moves."""

from pathlib import Path
import hashlib
import json
import os
import stat

from installer.download_storage import (
    _open_private_directory,
)


LEDGER_NAME = "restore-moves.jsonl"
MAX_RECORD_BYTES = 32768
MAX_LEDGER_BYTES = 128 * 1024 * 1024


class RestoreMoveLedgerError(RuntimeError):
    """Move ledger unavailable or inconsistent."""


def _require(condition, message):
    if not condition:
        raise RestoreMoveLedgerError(message)


def _canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def _validate_path(path):
    _require(
        isinstance(path, Path)
        and path.is_absolute()
        and path != Path("/")
        and ".." not in path.parts
        and path.parent.resolve() == path.parent
        and not any(
            ord(character) < 32
            or ord(character) == 127
            for character in str(path)
        ),
        "Invalid move path.",
    )


def _encode(document):
    return _canonical({
        "document": document,
        "sha256": hashlib.sha256(
            _canonical(document)
        ).hexdigest(),
    }) + b"\n"


def _decode(raw):
    try:
        envelope = json.loads(raw.decode("ascii"))
        document = envelope["document"]

        _require(
            isinstance(document, dict)
            and _encode(document) == raw,
            "Move record integrity mismatch.",
        )

        return document

    except RestoreMoveLedgerError:
        raise

    except (
        ValueError,
        TypeError,
        KeyError,
        UnicodeError,
        RecursionError,
    ) as exc:
        raise RestoreMoveLedgerError(
            "Invalid move record."
        ) from exc


def _validate_record(record, sequence):
    _require(
        set(record) == {
            "schema",
            "sequence",
            "phase",
            "source",
            "destination",
            "identity",
        }
        and type(record["schema"]) is int
        and record["schema"] == 1
        and type(record["sequence"]) is int
        and record["sequence"] == sequence
        and record["phase"] in {
            "forward_intent",
            "forward_done",
            "forward_cancelled",
            "reverse_intent",
            "reverse_done",
        },
        "Invalid move record fields.",
    )

    for key in ("source", "destination"):
        _require(
            isinstance(record[key], str),
            "Invalid recorded path.",
        )

        _validate_path(Path(record[key]))

    _require(
        record["source"] != record["destination"],
        "Identical move paths.",
    )

    identity = record["identity"]

    _require(
        isinstance(identity, list)
        and len(identity) == 3
        and all(
            type(value) is int and value >= 0
            for value in identity
        )
        and identity[2] in {
            stat.S_IFREG,
            stat.S_IFDIR,
            stat.S_IFLNK,
        },
        "Invalid recorded identity.",
    )


def _validate_sequence(records):
    pending = None
    completed = []

    for record in records:
        phase = record["phase"]

        move = (
            record["source"],
            record["destination"],
            tuple(record["identity"]),
        )

        if phase == "forward_intent":
            _require(
                pending is None,
                "Unresolved move intent.",
            )

            pending = ("forward", move)

        elif phase == "forward_done":
            _require(
                pending == ("forward", move),
                "Unmatched forward completion.",
            )

            completed.append(move)
            pending = None

        elif phase == "forward_cancelled":
            _require(
                pending == ("forward", move),
                "Unmatched forward cancellation.",
            )

            pending = None

        elif phase == "reverse_intent":
            _require(
                pending is None
                and bool(completed)
                and completed[-1] == move,
                "Invalid rollback order.",
            )

            pending = ("reverse", move)

        elif phase == "reverse_done":
            _require(
                pending == ("reverse", move),
                "Unmatched reverse completion.",
            )

            completed.pop()
            pending = None

    return pending, tuple(completed)


def _validate_file(info):
    _require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and info.st_nlink == 1
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_size <= MAX_LEDGER_BYTES,
        "Unsafe move ledger file.",
    )


def _read(directory):
    descriptor = os.open(
        LEDGER_NAME,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory,
    )

    with os.fdopen(descriptor, "rb") as source:
        before = os.fstat(source.fileno())
        _validate_file(before)

        records = []
        total = 0

        while True:
            raw = source.readline(MAX_RECORD_BYTES + 1)

            if not raw:
                break

            total += len(raw)

            _require(
                len(raw) <= MAX_RECORD_BYTES
                and raw.endswith(b"\n")
                and total <= MAX_LEDGER_BYTES,
                "Incomplete or oversized move record.",
            )

            record = _decode(raw)

            _validate_record(
                record, len(records) + 1
            )

            records.append(record)

        after = os.fstat(source.fileno())

        current = os.stat(
            LEDGER_NAME,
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
            total == before.st_size
            and identity(before) == identity(after)
            and identity(before) == identity(current),
            "Move ledger changed during reading.",
        )

    _validate_sequence(records)

    return tuple(records)


class RestoreMoveLedger:
    """Single-writer ledger under caller-owned maintenance locks."""

    def __init__(self, root):
        directory = _open_private_directory(root)

        try:
            descriptor = os.open(
                LEDGER_NAME,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                0o600,
                dir_fd=directory,
            )

            try:
                os.fchmod(descriptor, 0o600)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

            os.fsync(directory)

            info = os.fstat(directory)

            self._root_identity = (
                info.st_dev,
                info.st_ino,
            )

        finally:
            os.close(directory)

        self.root = root

    @classmethod
    def reopen(cls, root):
        directory = _open_private_directory(root)

        try:
            _read(directory)

            info = os.fstat(directory)

            instance = cls.__new__(cls)
            instance.root = root
            instance._root_identity = (
                info.st_dev,
                info.st_ino,
            )

            return instance

        finally:
            os.close(directory)

    def _open(self):
        directory = _open_private_directory(self.root)
        info = os.fstat(directory)

        if (
            info.st_dev,
            info.st_ino,
        ) != self._root_identity:
            os.close(directory)

            raise RestoreMoveLedgerError(
                "Move ledger directory changed."
            )

        return directory

    def records(self):
        directory = self._open()

        try:
            return _read(directory)
        finally:
            os.close(directory)

    def append(
        self,
        phase,
        source,
        destination,
        identity,
    ):
        _validate_path(source)
        _validate_path(destination)

        directory = self._open()

        try:
            previous = _read(directory)

            document = {
                "schema": 1,
                "sequence": len(previous) + 1,
                "phase": phase,
                "source": str(source),
                "destination": str(destination),
                "identity": list(identity),
            }

            _validate_record(
                document, len(previous) + 1
            )

            expected = previous + (document,)

            _validate_sequence(expected)

            raw = _encode(document)

            _require(
                len(raw) <= MAX_RECORD_BYTES,
                "Move record too large.",
            )

            descriptor = os.open(
                LEDGER_NAME,
                os.O_WRONLY
                | os.O_APPEND
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
                dir_fd=directory,
            )

            with os.fdopen(descriptor, "ab") as output:
                info = os.fstat(output.fileno())

                _validate_file(info)

                _require(
                    info.st_size + len(raw)
                    <= MAX_LEDGER_BYTES,
                    "Move ledger size limit exceeded.",
                )

                output.write(raw)
                output.flush()
                os.fsync(output.fileno())

            _require(
                _read(directory) == expected,
                "Move ledger readback failed.",
            )

        finally:
            os.close(directory)


def inspect_move_ledger(root):
    """Read persistent evidence without modifying any file."""

    directory = _open_private_directory(root)

    try:
        return _read(directory)
    finally:
        os.close(directory)
