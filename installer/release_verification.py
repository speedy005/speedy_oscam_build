"""Combined release verification for installation and updates."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import hashlib
import hmac

from app.core.version import parse_version
from installer.release_archive import (
    ArchiveReport,
    ReleaseArchiveError,
    _validate_digest,
)
from installer.release_extraction import staged_release
from installer.release_manifest import (
    MAX_MANIFEST_BYTES,
    ManifestError,
    ReleaseManifest,
    parse_manifest,
    verify_manifest,
)


class ReleaseVerificationError(ValueError):
    """Release verification failed."""


@dataclass(frozen=True)
class ReleaseExpectation:
    version: str
    archive_sha256: str
    manifest_sha256: str


@dataclass(frozen=True)
class VerifiedRelease:
    root: Path
    manifest: ReleaseManifest
    archive: ArchiveReport
    expectation: ReleaseExpectation


def validate_expectation(expectation):
    if not isinstance(expectation, ReleaseExpectation):
        raise ReleaseVerificationError(
            "Invalid release expectation."
        )

    try:
        parse_version(expectation.version)

        archive_digest = _validate_digest(
            expectation.archive_sha256
        )

        manifest_digest = _validate_digest(
            expectation.manifest_sha256
        )

    except ValueError as exc:
        raise ReleaseVerificationError(
            "Invalid expected release metadata."
        ) from exc

    return ReleaseExpectation(
        version=expectation.version,
        archive_sha256=archive_digest,
        manifest_sha256=manifest_digest,
    )


def verify_manifest_document(raw, expectation):
    expectation = validate_expectation(expectation)

    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= MAX_MANIFEST_BYTES
    ):
        raise ReleaseVerificationError(
            "Invalid release manifest document."
        )

    actual = hashlib.sha256(raw).hexdigest()

    if not hmac.compare_digest(
        actual,
        expectation.manifest_sha256,
    ):
        raise ReleaseVerificationError(
            "Manifest SHA256 mismatch."
        )

    try:
        manifest = parse_manifest(raw)

    except ManifestError as exc:
        raise ReleaseVerificationError(
            "Release manifest rejected."
        ) from exc

    if manifest.version != expectation.version:
        raise ReleaseVerificationError(
            "Manifest version mismatch."
        )

    return manifest


@contextmanager
def verified_release(
    archive: Path,
    manifest_document: bytes,
    expectation: ReleaseExpectation,
    *,
    staging_parent: Path,
):
    """Yield a verified temporary release without installing it."""

    expectation = validate_expectation(expectation)

    manifest = verify_manifest_document(
        manifest_document,
        expectation,
    )

    with staged_release(
        archive,
        expectation.archive_sha256,
        staging_parent=staging_parent,
    ) as (root, report):

        expected_files = {
            record.path for record in manifest.files
        }

        if set(report.files) != expected_files:
            raise ReleaseVerificationError(
                "Archive and manifest inventory mismatch."
            )

        expected_size = sum(
            record.size for record in manifest.files
        )

        if report.extracted_bytes != expected_size:
            raise ReleaseVerificationError(
                "Archive and manifest size mismatch."
            )

        if not hmac.compare_digest(
            report.sha256,
            expectation.archive_sha256,
        ):
            raise ReleaseVerificationError(
                "Verified archive checksum mismatch."
            )

        try:
            actual = verify_manifest(root, manifest)

        except ManifestError as exc:
            raise ReleaseVerificationError(
                "Extracted release integrity mismatch."
            ) from exc

        if actual.version != expectation.version:
            raise ReleaseVerificationError(
                "Extracted release version mismatch."
            )

        yield VerifiedRelease(
            root=root,
            manifest=actual,
            archive=report,
            expectation=expectation,
        )
