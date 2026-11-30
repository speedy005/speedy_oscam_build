"""Persistent completion receipt for restore startup release."""

import hashlib
import json
import os
import re
import stat

from installer.download_storage import (
    _open_private_directory,
)

from installer.restore_journal import (
    encode_restore_journal,
)


RECEIPT_NAME = "restore-release-receipt.json"
MAX_RECEIPT_BYTES = 65536


class RestoreReleaseReceiptError(RuntimeError):
    """Invalid or unavailable restore completion receipt."""


def _require(condition, message):
    if not condition:
        raise RestoreReleaseReceiptError(message)


def _canonical(document):
    return json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")


def _identity(info):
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
    try:
        descriptor = os.open(
            RECEIPT_NAME,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory,
        )

    except FileNotFoundError:
        return None

    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())

        _require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == os.geteuid()
            and before.st_nlink == 1
            and stat.S_IMODE(before.st_mode) == 0o600
            and 0 < before.st_size <= MAX_RECEIPT_BYTES,
            "Unsafe restore release receipt.",
        )

        raw = stream.read(MAX_RECEIPT_BYTES + 1)

        after = os.fstat(stream.fileno())

        current = os.stat(
            RECEIPT_NAME,
            dir_fd=directory,
            follow_symlinks=False,
        )

        _require(
            _identity(before)
            == _identity(after)
            == _identity(current)
            and len(raw) == before.st_size,
            "Restore release receipt changed.",
        )

        return raw


def persist_restore_release_receipt(
    control, journal, binding_sha256, manifest_sha256
):
    """Persist verified terminal evidence before marker removal."""

    try:
        _require(
            journal.state in {
                "committed", "rolled_back"
            }
            and control.name == journal.transaction_id,
            "Terminal transaction evidence required.",
        )

        for digest in (
            binding_sha256, manifest_sha256
        ):
            _require(
                isinstance(digest, str)
                and re.fullmatch(
                    r"[0-9a-f]{64}", digest
                ) is not None,
                "Invalid receipt digest.",
            )

        _require(
            journal.binding_sha256 == binding_sha256,
            "Receipt binding anchor mismatch.",
        )

        expected_manifest = (
            journal.current_sha256
            if journal.state == "rolled_back"
            else journal.restored_sha256
        )

        _require(
            manifest_sha256 == expected_manifest,
            "Receipt manifest mismatch.",
        )

        document = {
            "schema": 1,
            "transaction_id": journal.transaction_id,
            "state": journal.state,
            "binding_sha256": binding_sha256,
            "manifest_sha256": manifest_sha256,
            "journal": json.loads(
                encode_restore_journal(journal)
            ),
            "release_prepared": True,
        }

        raw = _canonical({
            "document": document,
            "sha256": hashlib.sha256(
                _canonical(document)
            ).hexdigest(),
        }) + b"\n"

        _require(
            len(raw) <= MAX_RECEIPT_BYTES,
            "Restore release receipt too large.",
        )

        directory = _open_private_directory(control)

        try:
            existing = _read(directory)

            if existing is None:
                descriptor = os.open(
                    RECEIPT_NAME,
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | os.O_NOFOLLOW
                    | os.O_CLOEXEC,
                    0o600,
                    dir_fd=directory,
                )

                with os.fdopen(
                    descriptor, "wb"
                ) as stream:
                    os.fchmod(
                        stream.fileno(), 0o600
                    )

                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())

            else:
                _require(
                    existing == raw,
                    "Existing release receipt mismatch.",
                )

                descriptor = os.open(
                    RECEIPT_NAME,
                    os.O_RDONLY
                    | os.O_NOFOLLOW
                    | os.O_NONBLOCK
                    | os.O_CLOEXEC,
                    dir_fd=directory,
                )

                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)

            os.fsync(directory)

            _require(
                _read(directory) == raw,
                "Release receipt readback failed.",
            )

        finally:
            os.close(directory)

        return hashlib.sha256(raw).hexdigest()

    except RestoreReleaseReceiptError:
        raise

    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
    ) as exc:
        raise RestoreReleaseReceiptError(
            "Cannot persist restore release receipt."
        ) from exc
