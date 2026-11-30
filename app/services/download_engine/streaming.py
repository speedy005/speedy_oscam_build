"""Bounded streaming and integrity verification."""

import hashlib
import hmac
import re
from dataclasses import dataclass
from typing import BinaryIO, Iterable


MAX_STREAM_BYTES = 8 * 1024**3
MAX_CHUNK_BYTES = 1024**2

SHA256_PATTERN = re.compile(r"[a-fA-F0-9]{64}")


MD5_PATTERN = re.compile(r"[a-fA-F0-9]{32}")


class StreamIntegrityError(ValueError):
    """Stream failed integrity verification."""


@dataclass(frozen=True)
class StreamResult:
    size_bytes: int
    sha256: str
    chunks_written: int


def validate_expected_checksums(
    expected_sha256,
    expected_md5=None,
):
    if expected_sha256 is None and expected_md5 is None:
        raise StreamIntegrityError(
            "Expected checksum required."
        )

    if expected_sha256 is not None and (
        not isinstance(expected_sha256, str)
        or not SHA256_PATTERN.fullmatch(expected_sha256)
    ):
        raise StreamIntegrityError(
            "Invalid expected SHA256."
        )

    if expected_md5 is not None and (
        not isinstance(expected_md5, str)
        or not MD5_PATTERN.fullmatch(expected_md5)
    ):
        raise StreamIntegrityError(
            "Invalid expected MD5."
        )


def stream_verified(
    chunks: Iterable[bytes],
    output: BinaryIO,
    *,
    expected_size: int,
    expected_sha256: str | None,
    expected_md5: str | None = None,
) -> StreamResult:
    """Write bounded chunks and verify size and expected checksums.

    Output must be a private temporary file.
    The caller must discard it on any failure.
    """

    if (
        type(expected_size) is not int
        or not 0 < expected_size <= MAX_STREAM_BYTES
    ):
        raise StreamIntegrityError(
            "Invalid expected size."
        )

    validate_expected_checksums(
        expected_sha256,
        expected_md5,
    )

    digest = hashlib.sha256()

    original_digest = (
        hashlib.md5(usedforsecurity=False)
        if expected_md5 is not None
        else None
    )
    total = 0
    count = 0

    for chunk in chunks:
        if not isinstance(chunk, bytes):
            raise StreamIntegrityError(
                "Invalid stream chunk."
            )

        if not chunk:
            continue

        if len(chunk) > MAX_CHUNK_BYTES:
            raise StreamIntegrityError(
                "Stream chunk too large."
            )

        if total + len(chunk) > expected_size:
            raise StreamIntegrityError(
                "Stream exceeds expected size."
            )

        written = output.write(chunk)

        if written != len(chunk):
            raise StreamIntegrityError(
                "Incomplete stream write."
            )

        digest.update(chunk)

        if original_digest is not None:
            original_digest.update(chunk)
        total += written
        count += 1

    if total != expected_size:
        raise StreamIntegrityError(
            "Stream size mismatch."
        )

    actual_sha256 = digest.hexdigest()

    if expected_sha256 is not None and not hmac.compare_digest(
        actual_sha256,
        expected_sha256.lower(),
    ):
        raise StreamIntegrityError(
            "SHA256 checksum mismatch."
        )

    if original_digest is not None and not hmac.compare_digest(
        original_digest.hexdigest(),
        expected_md5.lower(),
    ):
        raise StreamIntegrityError(
            "MD5 checksum mismatch."
        )

    return StreamResult(
        size_bytes=total,
        sha256=actual_sha256,
        chunks_written=count,
    )
