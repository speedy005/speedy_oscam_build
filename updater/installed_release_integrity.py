"""Read-only integrity checks for installed release files."""

from dataclasses import dataclass
from pathlib import Path
import os
import stat

from app.core.version import read_version

from installer.installed_file_integrity import (
    ExpectedInstalledFile,
    InstalledFileError,
    verify_installed_files,
)

from updater.release_identity import ReleaseIdentity

from updater.release_manifest_binding import (
    bind_release_manifest,
)


class InstalledReleaseIntegrityError(ValueError):
    """Invalid or unsafe installed release inspection."""


@dataclass(frozen=True)
class InstalledReleaseIntegrity:
    program_root: Path
    identity: ReleaseIdentity
    status: str
    reason: str
    missing: tuple[str, ...] = ()
    verified_files: int = 0
    verified_bytes: int = 0
    manifest_binding_verified: bool = True
    expected_files_verified: bool = False
    installed_version_verified: bool = False
    complete_inventory_verified: bool = False
    release_authentication_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def _validate_root(root):
    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or ".." in root.parts
        or root.name != "speedy_oscam_build"
        or root.resolve() != root
        or not root.is_dir()
    ):
        raise InstalledReleaseIntegrityError(
            "Unsafe installed program root."
        )

    info = root.lstat()

    if not stat.S_ISDIR(info.st_mode):
        raise InstalledReleaseIntegrityError(
            "Invalid installed program directory."
        )

    return info.st_dev, info.st_ino


def _inspect_expected_paths(root, records):
    missing = []

    for record in records:
        current = root
        parts = record.path.split("/")

        for index, component in enumerate(parts):
            current = current / component

            try:
                info = current.lstat()

            except FileNotFoundError:
                missing.append(record.path)
                break

            if index < len(parts) - 1:
                if not stat.S_ISDIR(info.st_mode):
                    raise InstalledReleaseIntegrityError(
                        "Unsafe installed file parent."
                    )

            elif (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
            ):
                raise InstalledReleaseIntegrityError(
                    "Unsafe installed file entry."
                )

    return tuple(sorted(missing))


def inspect_installed_release(
    program_root,
    identity,
    manifest_document,
):
    """Verify expected release files without modifying them."""

    bound = bind_release_manifest(
        identity,
        manifest_document,
    )

    root_identity = _validate_root(program_root)

    def result(status, reason, **kwargs):
        return InstalledReleaseIntegrity(
            program_root=program_root,
            identity=identity,
            status=status,
            reason=reason,
            **kwargs,
        )

    records = bound.manifest.files

    try:
        missing = _inspect_expected_paths(
            program_root,
            records,
        )

    except (OSError, InstalledReleaseIntegrityError):
        return result(
            "blocked",
            "unsafe_installed_file",
        )

    if missing:
        return result(
            "repair_required",
            "missing_release_files",
            missing=missing,
        )

    expected = tuple(
        ExpectedInstalledFile(
            relative_path=item.path,
            size=item.size,
            sha256=item.sha256,
        )
        for item in records
    )

    try:
        verified = verify_installed_files(
            program_root,
            expected,
        )

    except (OSError, InstalledFileError):
        return result(
            "blocked",
            "installed_file_integrity_mismatch",
        )

    expected_bytes = sum(
        item.size for item in records
    )

    if (
        verified.expected_files_verified is not True
        or type(verified.verified_files) is not int
        or verified.verified_files != len(records)
        or type(verified.verified_bytes) is not int
        or verified.verified_bytes != expected_bytes
        or verified.installation_complete is not False
        or verified.startup_authorized is not False
        or verified.production_authorized is not False
    ):
        return result(
            "blocked",
            "invalid_file_verification_result",
        )

    try:
        actual_version = read_version(
            program_root / "VERSION"
        )

    except (OSError, ValueError):
        return result(
            "blocked",
            "invalid_installed_version",
        )

    if actual_version != identity.version:
        return result(
            "blocked",
            "installed_version_mismatch",
        )

    try:
        if (
            _validate_root(program_root) != root_identity
            or _inspect_expected_paths(
                program_root,
                records,
            )
        ):
            return result(
                "blocked",
                "installed_release_changed",
            )

        repeated = verify_installed_files(
            program_root,
            expected,
        )

        if repeated != verified:
            return result(
                "blocked",
                "installed_release_changed",
            )

        if _validate_root(program_root) != root_identity:
            return result(
                "blocked",
                "installed_release_changed",
            )

    except (
        OSError,
        InstalledFileError,
        InstalledReleaseIntegrityError,
    ):
        return result(
            "blocked",
            "installed_release_changed",
        )

    return result(
        "verification_required",
        "expected_release_files_verified",
        verified_files=verified.verified_files,
        verified_bytes=verified.verified_bytes,
        expected_files_verified=True,
        installed_version_verified=True,
    )
