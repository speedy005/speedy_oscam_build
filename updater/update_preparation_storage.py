"""Immutable, non-authorizing update preparation records."""

from dataclasses import asdict, dataclass
from pathlib import Path
import hashlib
import hmac
import json
import os
import re
import secrets
import stat

from installer.download_storage import (
    _open_private_directory,
)

from installer.installation_transaction import (
    _identity,
    _unique_object,
)

from installer.backup_catalog import BACKUP_ID_PATTERN

from updater.release_identity import (
    ReleaseIdentity,
    compare_release_identities,
)


MAX_RECORD_BYTES = 16384
SCHEMA_VERSION = 1


class UpdatePreparationStorageError(ValueError):
    """Invalid or unsafe persistent update evidence."""


@dataclass(frozen=True)
class UpdatePreparationRecord:
    transaction_id: str
    program_root: str
    runtime_root: str
    archive_root: str
    installed: ReleaseIdentity
    available: ReleaseIdentity
    channel: str
    backup_id: str
    archive_sha256: str
    backup_manifest_sha256: str
    archive_size: int
    schema: int = SCHEMA_VERSION
    evidence_only: bool = True
    production_authorized: bool = False
    update_authorized: bool = False
    update_performed: bool = False


def _require(condition, message):
    if not condition:
        raise UpdatePreparationStorageError(message)


def _filename(transaction_id):
    _require(
        type(transaction_id) is str
        and re.fullmatch(
            r"[0-9a-f]{32}", transaction_id
        ) is not None,
        "Invalid transaction ID.",
    )

    return (
        "update-preparation-"
        + transaction_id
        + ".json"
    )


def validate_record(record):
    _require(
        type(record) is UpdatePreparationRecord,
        "Update preparation record required.",
    )

    _filename(record.transaction_id)

    _require(
        type(record.schema) is int
        and record.schema == SCHEMA_VERSION,
        "Unsupported record schema.",
    )

    roots = []

    for value in (
        record.program_root,
        record.runtime_root,
        record.archive_root,
    ):
        _require(
            type(value) is str
            and 0 < len(value) <= 4096
            and not any(
                ord(character) < 32
                or ord(character) == 127
                for character in value
            ),
            "Invalid record directory.",
        )

        root = Path(value)

        _require(
            root.is_absolute()
            and root != Path("/")
            and ".." not in root.parts
            and str(root) == value,
            "Unsafe record directory.",
        )

        roots.append(root)

    _require(
        roots[0].name == "speedy_oscam_build",
        "Invalid program directory.",
    )

    for index, root in enumerate(roots):
        for other in roots[index + 1:]:
            _require(
                root != other
                and root not in other.parents
                and other not in root.parents,
                "Overlapping record directories.",
            )

    _require(
        type(record.installed) is ReleaseIdentity
        and type(record.available) is ReleaseIdentity,
        "Invalid release identity.",
    )

    _require(
        type(record.channel) is str
        and record.channel in ("stable", "preview"),
        "Invalid update channel.",
    )

    try:
        decision = compare_release_identities(
            record.installed,
            record.available,
            channel=record.channel,
        )

    except (ValueError, TypeError) as exc:
        raise UpdatePreparationStorageError(
            "Invalid record release identities."
        ) from exc

    _require(
        decision.status == "update_available"
        and decision.update_available is True
        and decision.release_conflict is False,
        "Record does not describe an update candidate.",
    )

    _require(
        type(record.backup_id) is str
        and re.fullmatch(
            BACKUP_ID_PATTERN, record.backup_id
        ) is not None,
        "Invalid backup ID.",
    )

    for digest in (
        record.archive_sha256,
        record.backup_manifest_sha256,
    ):
        _require(
            type(digest) is str
            and re.fullmatch(
                r"[0-9a-f]{64}", digest
            ) is not None
            and digest != "0" * 64,
            "Invalid backup digest.",
        )

    _require(
        type(record.archive_size) is int
        and 0 < record.archive_size <= 2**63 - 1,
        "Invalid backup size.",
    )

    _require(
        record.evidence_only is True
        and record.production_authorized is False
        and record.update_authorized is False
        and record.update_performed is False,
        "Unsupported record authorization.",
    )

    return record


def _canonical(document):
    return (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        + b"\n"
    )


def encode_record(record):
    validate_record(record)

    payload = asdict(record)

    raw = _canonical({
        "record": payload,
        "sha256": hashlib.sha256(
            _canonical(payload)
        ).hexdigest(),
    })

    _require(
        len(raw) <= MAX_RECORD_BYTES,
        "Record size limit exceeded.",
    )

    return raw


def decode_record(raw):
    _require(
        type(raw) is bytes
        and 0 < len(raw) <= MAX_RECORD_BYTES,
        "Invalid record document size.",
    )

    try:
        envelope = json.loads(
            raw.decode("ascii"),
            object_pairs_hook=_unique_object,
        )

        _require(
            type(envelope) is dict
            and set(envelope) == {"record", "sha256"}
            and type(envelope["record"]) is dict
            and type(envelope["sha256"]) is str,
            "Invalid record envelope.",
        )

        payload = envelope["record"]

        expected = hashlib.sha256(
            _canonical(payload)
        ).hexdigest()

        _require(
            hmac.compare_digest(
                expected, envelope["sha256"]
            ),
            "Record checksum mismatch.",
        )

        values = dict(payload)

        for key in ("installed", "available"):
            values[key] = ReleaseIdentity(
                **values[key]
            )

        record = UpdatePreparationRecord(**values)

        _require(
            encode_record(record) == raw,
            "Noncanonical record document.",
        )

        return record

    except UpdatePreparationStorageError:
        raise

    except (
        ValueError,
        TypeError,
        KeyError,
        UnicodeError,
        RecursionError,
    ) as exc:
        raise UpdatePreparationStorageError(
            "Malformed preparation record."
        ) from exc


def _verify_directory(root, directory):
    current = _open_private_directory(root)

    try:
        before = os.fstat(directory)
        after = os.fstat(current)

        _require(
            (before.st_dev, before.st_ino)
            == (after.st_dev, after.st_ino),
            "Record directory changed.",
        )

    finally:
        os.close(current)


def _read(directory, transaction_id):
    name = _filename(transaction_id)

    try:
        descriptor = os.open(
            name,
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
            and 0 < before.st_size <= MAX_RECORD_BYTES,
            "Unsafe preparation record file.",
        )

        raw = stream.read(MAX_RECORD_BYTES + 1)

        after = os.fstat(stream.fileno())

        current = os.stat(
            name,
            dir_fd=directory,
            follow_symlinks=False,
        )

        _require(
            len(raw) == before.st_size
            and _identity(before) == _identity(after)
            and _identity(after) == _identity(current),
            "Preparation record changed.",
        )

    record = decode_record(raw)

    _require(
        record.transaction_id == transaction_id,
        "Preparation record transaction mismatch.",
    )

    return record


def read_update_preparation(control_root, transaction_id):
    """Read historical evidence without changing the journal."""

    _filename(transaction_id)

    try:
        directory = _open_private_directory(control_root)

        try:
            record = _read(directory, transaction_id)

            _verify_directory(control_root, directory)

            return record

        finally:
            os.close(directory)

    except (OSError, ValueError) as exc:
        raise UpdatePreparationStorageError(
            "Preparation record inspection failed."
        ) from exc


def publish_update_preparation(control_root, record):
    """Publish immutable evidence, not an execution capability.

    Transaction ownership and live backup verification
    must be enforced by the integration layer.
    """

    raw = encode_record(record)
    name = _filename(record.transaction_id)

    try:
        directory = _open_private_directory(control_root)

        try:
            temporary = (
                ".update-preparation-pending-"
                + secrets.token_hex(16)
            )

            descriptor = os.open(
                temporary,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_CLOEXEC,
                0o600,
                dir_fd=directory,
            )

            try:
                with os.fdopen(descriptor, "wb") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())

                _verify_directory(control_root, directory)

                os.link(
                    temporary,
                    name,
                    src_dir_fd=directory,
                    dst_dir_fd=directory,
                    follow_symlinks=False,
                )

            finally:
                os.unlink(
                    temporary,
                    dir_fd=directory,
                )

            os.fsync(directory)

            _require(
                _read(directory, record.transaction_id)
                == record,
                "Published preparation record mismatch.",
            )

            _verify_directory(control_root, directory)

            return record

        finally:
            os.close(directory)

    except (OSError, ValueError) as exc:
        raise UpdatePreparationStorageError(
            "Preparation record publication failed."
        ) from exc
