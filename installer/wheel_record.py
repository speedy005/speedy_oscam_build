"""Static verification of internal wheel RECORD integrity."""

from dataclasses import dataclass
from io import BytesIO, StringIO
import base64
import csv
import hashlib
import hmac
import re
import zipfile

from installer.wheel_metadata import (
    WheelMetadata,
    WheelMetadataError,
    MAX_MEMBERS,
    MAX_MEMBER_BYTES,
    MAX_EXPANDED_BYTES,
    MAX_METADATA_BYTES,
    _read_verified_wheel,
    _validate_member,
    inspect_wheel_metadata,
)


CHUNK_SIZE = 128 * 1024

DIGEST_PATTERN = re.compile(
    r"sha256=([A-Za-z0-9_-]{43})"
)

SIZE_PATTERN = re.compile(
    r"0|[1-9][0-9]{0,9}"
)


class WheelRecordError(ValueError):
    """Invalid wheel RECORD or internal file integrity."""


@dataclass(frozen=True)
class VerifiedWheelRecord:
    metadata: WheelMetadata
    filename: str
    sha256: str
    verified_files: tuple[str, ...]
    verified_bytes: int
    record_contents_verified: bool = True
    dependency_closure_verified: bool = False
    installation_authorized: bool = False


def _decode_digest(value):
    match = DIGEST_PATTERN.fullmatch(value)

    if match is None:
        raise WheelRecordError(
            "Invalid RECORD SHA256 digest."
        )

    encoded = match.group(1)

    try:
        raw = base64.urlsafe_b64decode(
            encoded + "="
        )

    except ValueError as exc:
        raise WheelRecordError(
            "Invalid RECORD digest encoding."
        ) from exc

    canonical = (
        base64.urlsafe_b64encode(raw)
        .decode("ascii")
        .rstrip("=")
    )

    if len(raw) != 32 or canonical != encoded:
        raise WheelRecordError(
            "Noncanonical RECORD digest."
        )

    return raw


def _parse_record(raw, record_name, expected):
    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= MAX_METADATA_BYTES
        or b"\x00" in raw
    ):
        raise WheelRecordError(
            "Invalid RECORD document."
        )

    try:
        content = raw.decode("utf-8")

        rows = csv.reader(
            StringIO(content, newline=""),
            strict=True,
        )

        entries = {}

        for row in rows:
            if len(row) != 3:
                raise WheelRecordError(
                    "Invalid RECORD column count."
                )

            name, digest, size = row

            if name not in expected:
                raise WheelRecordError(
                    "Unexpected RECORD file."
                )

            if name in entries:
                raise WheelRecordError(
                    "Duplicate RECORD file."
                )

            if name == record_name:
                if digest or size:
                    raise WheelRecordError(
                        "RECORD must not hash itself."
                    )

                entries[name] = None

            else:
                if SIZE_PATTERN.fullmatch(size) is None:
                    raise WheelRecordError(
                        "Invalid RECORD file size."
                    )

                length = int(size)

                if length > MAX_MEMBER_BYTES:
                    raise WheelRecordError(
                        "RECORD file size exceeds limit."
                    )

                entries[name] = (
                    _decode_digest(digest),
                    length,
                )

            if len(entries) > MAX_MEMBERS:
                raise WheelRecordError(
                    "Too many RECORD entries."
                )

    except (UnicodeError, csv.Error) as exc:
        raise WheelRecordError(
            "Malformed RECORD document."
        ) from exc

    if set(entries) != expected:
        raise WheelRecordError(
            "Incomplete RECORD file list."
        )

    return entries


def verify_wheel_record(path, wheel):
    """Verify every regular wheel member against RECORD."""

    try:
        metadata = inspect_wheel_metadata(
            path, wheel
        )

        raw = _read_verified_wheel(
            path, wheel
        )

        with zipfile.ZipFile(BytesIO(raw)) as archive:
            members = archive.infolist()

            if not 0 < len(members) <= MAX_MEMBERS:
                raise WheelRecordError(
                    "Invalid wheel member count."
                )

            files = {}
            names = set()
            expanded = 0

            for info in members:
                _validate_member(info)

                key = (
                    info.filename.rstrip("/")
                    .casefold()
                )

                if key in names:
                    raise WheelRecordError(
                        "Duplicate wheel member."
                    )

                names.add(key)

                expanded += info.file_size

                if expanded > MAX_EXPANDED_BYTES:
                    raise WheelRecordError(
                        "Expanded wheel size exceeds limit."
                    )

                if not info.is_dir():
                    files[info.filename] = info

            records = [
                name
                for name in files
                if len(name.split("/")) == 2
                and name.endswith(".dist-info/RECORD")
            ]

            if len(records) != 1:
                raise WheelRecordError(
                    "Exactly one RECORD required."
                )

            record_name = records[0]
            record_info = files[record_name]

            if not (
                0 < record_info.file_size
                <= MAX_METADATA_BYTES
            ):
                raise WheelRecordError(
                    "Invalid RECORD member size."
                )

            with archive.open(record_info) as stream:
                record = stream.read(
                    MAX_METADATA_BYTES + 1
                )

            if len(record) != record_info.file_size:
                raise WheelRecordError(
                    "RECORD member size mismatch."
                )

            entries = _parse_record(
                record,
                record_name,
                set(files),
            )

            verified = []
            total = 0

            for name in sorted(files):
                if name == record_name:
                    continue

                info = files[name]
                expected_hash, expected_size = entries[name]

                if info.file_size != expected_size:
                    raise WheelRecordError(
                        "RECORD file size mismatch."
                    )

                digest = hashlib.sha256()
                received = 0

                with archive.open(info) as stream:
                    while True:
                        chunk = stream.read(CHUNK_SIZE)

                        if not chunk:
                            break

                        received += len(chunk)

                        if received > expected_size:
                            raise WheelRecordError(
                                "Wheel member size changed."
                            )

                        digest.update(chunk)

                if received != expected_size:
                    raise WheelRecordError(
                        "Wheel member size mismatch."
                    )

                if not hmac.compare_digest(
                    digest.digest(),
                    expected_hash,
                ):
                    raise WheelRecordError(
                        "RECORD SHA256 mismatch."
                    )

                total += received

                if total > MAX_EXPANDED_BYTES:
                    raise WheelRecordError(
                        "Verified size exceeds limit."
                    )

                verified.append(name)

            return VerifiedWheelRecord(
                metadata=metadata,
                filename=wheel.filename,
                sha256=wheel.sha256,
                verified_files=tuple(verified),
                verified_bytes=total,
            )

    except WheelRecordError:
        raise

    except (
        WheelMetadataError,
        ValueError,
        KeyError,
        OSError,
        RuntimeError,
        EOFError,
        zipfile.BadZipFile,
    ) as exc:
        raise WheelRecordError(
            "Wheel RECORD verification failed."
        ) from exc
