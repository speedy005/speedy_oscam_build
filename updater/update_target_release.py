"""Read-only verification of a locally staged update release."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import stat

from installer.release_manifest import (
    manifest_bytes,
    verify_manifest,
)

from installer.release_verification import (
    VerifiedRelease,
    validate_expectation,
)

from updater.release_exchange_plan import (
    verify_release_exchange_plan,
)


class UpdateTargetReleaseError(ValueError):
    """Target release verification failed."""


@dataclass(frozen=True)
class VerifiedUpdateTarget:
    transaction_id: str
    preparation_sha256: str
    target_root: Path
    target_identity: tuple
    version: str
    manifest_sha256: str
    archive_sha256: str
    verified_files: int
    verified_bytes: int
    incoming_files: int
    incoming_bytes: int
    target_files_verified: bool = True
    manifest_binding_verified: bool = True
    preparation_only: bool = True
    archive_reverified: bool = False
    installed_files_verified: bool = False
    backup_reverified: bool = False
    runtime_reserved: bool = False
    release_authentication_verified: bool = False
    exchange_authorized: bool = False
    exchange_performed: bool = False
    network_performed: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise UpdateTargetReleaseError(message)


def _root_identity(root):
    _require(
        type(root) is type(Path())
        and root.is_absolute()
        and root != Path("/")
        and ".." not in root.parts
        and root.resolve(strict=True) == root,
        "Unsafe target release path.",
    )

    info = root.lstat()

    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "Private target release required.",
    )

    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_mode,
    )


def _verify_separation(root, record):
    for value in (
        record.program_root,
        record.runtime_root,
        record.archive_root,
    ):
        protected = Path(value).resolve()

        _require(
            root != protected
            and root not in protected.parents
            and protected not in root.parents,
            "Target release overlaps protected storage.",
        )


def _verify_permissions(root, manifest):
    for entry in manifest.files:
        path = root / entry.path

        _require(
            path.resolve(strict=True) == path,
            "Unsafe target file path.",
        )

        info = path.lstat()

        _require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.geteuid()
            and not info.st_mode & 0o7000
            and not info.st_mode & 0o022,
            "Unsafe target file permissions.",
        )

        for parent in path.parents:
            if parent == root:
                break

            info = parent.lstat()

            _require(
                stat.S_ISDIR(info.st_mode)
                and info.st_uid == os.geteuid()
                and not info.st_mode & 0o7022,
                "Unsafe target directory permissions.",
            )


def verify_update_target(
    plan,
    record,
    installed_document,
    available_document,
    release,
):
    """Reverify a staged target without modifying any files."""

    try:
        expected = verify_release_exchange_plan(
            plan,
            record,
            installed_document,
            available_document,
        )

        _require(
            type(release) is VerifiedRelease,
            "Verified release required.",
        )

        root = release.root
        identity = _root_identity(root)

        _verify_separation(root, record)

        expectation = validate_expectation(
            release.expectation
        )

        _require(
            expectation.version
            == record.available.version
            and expectation.manifest_sha256
            == record.available.manifest_sha256,
            "Target release expectation mismatch.",
        )

        _require(
            manifest_bytes(release.manifest)
            == available_document,
            "Target manifest mismatch.",
        )

        _require(
            hashlib.sha256(
                available_document
            ).hexdigest()
            == expectation.manifest_sha256,
            "Target manifest checksum mismatch.",
        )

        actual = verify_manifest(
            root, release.manifest
        )

        _require(
            manifest_bytes(actual)
            == available_document,
            "Target file inventory mismatch.",
        )

        paths = tuple(
            sorted(item.path for item in actual.files)
        )

        total = sum(
            item.size for item in actual.files
        )

        _require(
            release.archive.sha256
            == expectation.archive_sha256
            and release.archive.files == paths
            and release.archive.extracted_bytes == total,
            "Target archive evidence mismatch.",
        )

        incoming = tuple(
            item.incoming
            for item in expected.operations
            if item.action in ("add", "replace")
        )

        actual_files = {
            item.path: item
            for item in actual.files
        }

        for item in incoming:
            _require(
                actual_files.get(item.path) == item,
                "Incoming file integrity mismatch.",
            )

        _require(
            sum(item.size for item in incoming)
            == expected.incoming_bytes,
            "Incoming file size mismatch.",
        )

        _verify_permissions(root, actual)

        _require(
            verify_manifest(root, actual) == actual,
            "Target release changed.",
        )

        _verify_permissions(root, actual)

        _require(
            _root_identity(root) == identity,
            "Target release directory changed.",
        )

        _verify_separation(root, record)

        return VerifiedUpdateTarget(
            transaction_id=expected.transaction_id,
            preparation_sha256=(
                expected.preparation_sha256
            ),
            target_root=root,
            target_identity=identity,
            version=actual.version,
            manifest_sha256=(
                expectation.manifest_sha256
            ),
            archive_sha256=(
                expectation.archive_sha256
            ),
            verified_files=len(actual.files),
            verified_bytes=total,
            incoming_files=len(incoming),
            incoming_bytes=expected.incoming_bytes,
        )

    except UpdateTargetReleaseError:
        raise

    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
    ) as exc:
        raise UpdateTargetReleaseError(
            "Update target verification failed."
        ) from exc


def reverify_update_target(
    evidence,
    plan,
    record,
    installed_document,
    available_document,
    release,
):
    """Reject stale or modified target evidence."""

    _require(
        type(evidence) is VerifiedUpdateTarget,
        "Verified update target required.",
    )

    current = verify_update_target(
        plan,
        record,
        installed_document,
        available_document,
        release,
    )

    _require(
        evidence == current,
        "Target verification evidence changed.",
    )

    for name, value in vars(current).items():
        _require(
            type(getattr(evidence, name)) is type(value),
            "Invalid target evidence field type.",
        )

    return current


def require_target_exchange_authorization(evidence):
    """Production exchange remains unavailable."""

    _require(
        type(evidence) is VerifiedUpdateTarget,
        "Verified update target required.",
    )

    raise UpdateTargetReleaseError(
        "Production target exchange unavailable."
    )
