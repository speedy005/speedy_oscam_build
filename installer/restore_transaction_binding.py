"""Persistent directory binding for restore transactions."""

import hashlib
import json
import os
import re
import stat

from pathlib import Path

from installer.download_storage import (
    _open_private_directory,
)


BINDING_NAME = "restore-binding.json"
MAX_BINDING_BYTES = 65536


class RestoreTransactionBindingError(ValueError):
    """Missing, invalid or changed transaction binding."""


def _require(condition, message):
    if not condition:
        raise RestoreTransactionBindingError(message)


def _canonical(document):
    return json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")


def _identity(path):
    _require(
        isinstance(path, Path)
        and path.is_absolute()
        and path != Path("/")
        and path.resolve() == path,
        "Invalid transaction directory.",
    )

    info = path.lstat()

    _require(
        stat.S_ISDIR(info.st_mode),
        "Transaction directory required.",
    )

    return {
        "path": str(path),
        "device": info.st_dev,
        "inode": info.st_ino,
        "owner": info.st_uid,
        "mode": stat.S_IMODE(info.st_mode),
    }


def _document(control, transaction_id, exchanges):
    _require(
        isinstance(transaction_id, str)
        and re.fullmatch(
            r"[0-9a-f]{32}", transaction_id
        ) is not None,
        "Invalid transaction identifier.",
    )

    _require(
        control.name == transaction_id,
        "Transaction directory mismatch.",
    )

    _require(
        isinstance(exchanges, (tuple, list))
        and len(exchanges) == 2,
        "Two exchange scopes required.",
    )

    groups = []
    paths = []

    for exchange in exchanges:
        _require(
            isinstance(exchange, (tuple, list))
            and len(exchange) == 4,
            "Invalid exchange binding.",
        )

        ledger, target, incoming, rollback = exchange

        _require(
            ledger.parent == control,
            "Ledger outside transaction directory.",
        )

        paths.extend(exchange)

        groups.append({
            "ledger": _identity(ledger),
            "target": _identity(target),
            "incoming": _identity(incoming),
            "rollback": _identity(rollback),
        })

    for index, left in enumerate(paths):
        for right in paths[index + 1:]:
            _require(
                left != right
                and left not in right.parents
                and right not in left.parents,
                "Overlapping transaction directories.",
            )

    for group in groups:
        for role in ("target", "incoming", "rollback"):
            path = Path(group[role]["path"])

            _require(
                path != control
                and path not in control.parents
                and control not in path.parents,
                "Exchange overlaps transaction control.",
            )

        _require(
            len({
                group[role]["device"]
                for role in (
                    "target",
                    "incoming",
                    "rollback",
                )
            }) == 1,
            "Exchange filesystem mismatch.",
        )

    groups.sort(
        key=lambda group: group["target"]["path"]
    )

    return {
        "schema": 1,
        "transaction_id": transaction_id,
        "control": _identity(control),
        "exchanges": groups,
    }


def _encode(document):
    return _canonical({
        "document": document,
        "sha256": hashlib.sha256(
            _canonical(document)
        ).hexdigest(),
    }) + b"\n"


def _file_identity(info):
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


def _read(directory):
    fd = os.open(
        BINDING_NAME,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory,
    )

    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == os.geteuid()
            and before.st_nlink == 1
            and stat.S_IMODE(before.st_mode) == 0o600
            and 0 < before.st_size <= MAX_BINDING_BYTES,
            "Unsafe transaction binding file.",
        )

        raw = stream.read(MAX_BINDING_BYTES + 1)

        after = os.fstat(stream.fileno())

        current = os.stat(
            BINDING_NAME,
            dir_fd=directory,
            follow_symlinks=False,
        )

        _require(
            _file_identity(before)
            == _file_identity(after)
            == _file_identity(current)
            and len(raw) == before.st_size,
            "Transaction binding changed during read.",
        )

    return raw


def create_restore_binding(
    control, transaction_id, exchanges
):
    try:
        document = _document(
            control, transaction_id, exchanges
        )

        raw = _encode(document)

        _require(
            len(raw) <= MAX_BINDING_BYTES,
            "Transaction binding too large.",
        )

        directory = _open_private_directory(control)

        try:
            info = os.fstat(directory)

            _require(
                info.st_dev
                == document["control"]["device"]
                and info.st_ino
                == document["control"]["inode"],
                "Transaction control changed.",
            )

            fd = os.open(
                BINDING_NAME,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                0o600,
                dir_fd=directory,
            )

            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())

            os.fsync(directory)

            _require(
                _read(directory) == raw,
                "Transaction binding write mismatch.",
            )

            _require(
                _document(
                    control, transaction_id, exchanges
                ) == document,
                "Transaction directories changed.",
            )

        finally:
            os.close(directory)

        return hashlib.sha256(raw).hexdigest()

    except RestoreTransactionBindingError:
        raise

    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise RestoreTransactionBindingError(
            "Cannot create transaction binding."
        ) from exc


def verify_restore_binding(
    control, transaction_id, exchanges
):
    try:
        expected = _document(
            control, transaction_id, exchanges
        )

        directory = _open_private_directory(control)

        try:
            info = os.fstat(directory)

            _require(
                info.st_dev
                == expected["control"]["device"]
                and info.st_ino
                == expected["control"]["inode"],
                "Transaction control changed.",
            )

            raw = _read(directory)

            _require(
                raw == _encode(expected),
                "Transaction binding mismatch.",
            )

            _require(
                _document(
                    control, transaction_id, exchanges
                ) == expected,
                "Transaction directories changed.",
            )

            _require(
                _read(directory) == raw,
                "Transaction binding changed.",
            )

        finally:
            os.close(directory)

        return hashlib.sha256(raw).hexdigest()

    except RestoreTransactionBindingError:
        raise

    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise RestoreTransactionBindingError(
            "Cannot verify transaction binding."
        ) from exc


def resolve_isolated_restore_exchanges(
    sandbox, transaction_id, expected_binding_sha256
):
    """Recover verified exchange paths for an isolated transaction."""

    import tempfile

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

    _require(
        isinstance(expected_binding_sha256, str)
        and re.fullmatch(
            r"[0-9a-f]{64}", expected_binding_sha256
        ) is not None,
        "Persistent binding digest required.",
    )

    control = sandbox / "control" / transaction_id
    directory = _open_private_directory(control)

    try:
        raw = _read(directory)

        _require(
            hashlib.sha256(raw).hexdigest()
            == expected_binding_sha256,
            "Persistent binding anchor mismatch.",
        )

        document = json.loads(raw)["document"]
        groups = document["exchanges"]

        _require(
            isinstance(groups, list)
            and len(groups) == 2,
            "Invalid exchange groups.",
        )

        exchanges = []

        for scope in ("program", "runtime"):
            target = sandbox / scope

            matching = [
                group for group in groups
                if group["target"]["path"]
                == str(target)
            ]

            _require(
                len(matching) == 1,
                "Invalid bound target.",
            )

            group = matching[0]

            ledger = Path(group["ledger"]["path"])
            incoming = Path(group["incoming"]["path"])
            rollback = Path(group["rollback"]["path"])

            _require(
                ledger == control / scope,
                "Invalid bound ledger.",
            )

            legacy = (
                incoming == sandbox / ("restored-" + scope)
                and rollback == sandbox / (scope + "-rollback")
            )

            workspace = incoming.parent

            local = (
                workspace.parent == sandbox
                and workspace.name.startswith(
                    ".speedy-restore-" + scope + "-"
                )
                and incoming == workspace / "incoming"
                and rollback == workspace / "rollback"
            )

            _require(
                legacy or local,
                "Invalid isolated exchange layout.",
            )

            exchanges.append((
                ledger, target, incoming, rollback
            ))

        exchanges = tuple(exchanges)

        _require(
            verify_restore_binding(
                control, transaction_id, exchanges
            ) == expected_binding_sha256,
            "Resolved binding mismatch.",
        )

        _require(
            _read(directory) == raw,
            "Binding changed during resolution.",
        )

        return exchanges

    finally:
        os.close(directory)
