"""Revision-bound branding backup bundles."""

from dataclasses import dataclass

from .settings import BuildInfoError
from .metadata import validate_text
from .backup import (
    BrandingBackup,
    restore_branding_backup,
    update_branding_backup,
)


@dataclass(frozen=True)
class BrandingBackupBundle:
    source_id: str
    revision: str
    backups: tuple[BrandingBackup, ...]

    def __post_init__(self):
        for name in ("source_id", "revision"):
            value = getattr(self, name)
            validate_text(value, name, 256)

            if not value.strip():
                raise BuildInfoError(f"Empty {name}")

        if (
            not isinstance(self.backups, tuple)
            or not 1 <= len(self.backups) <= 2
        ):
            raise BuildInfoError("Invalid backup bundle")

        names = set()

        for backup in self.backups:
            if not isinstance(backup, BrandingBackup):
                raise BuildInfoError("Invalid backup entry")

            if backup.filename in names:
                raise BuildInfoError("Duplicate backup file")

            names.add(backup.filename)

    def to_dict(self):
        return {
            "version": 1,
            "source_id": self.source_id,
            "revision": self.revision,
            "backups": [
                backup.to_dict()
                for backup in self.backups
            ],
        }

    @classmethod
    def from_dict(cls, data):
        if (
            not isinstance(data, dict)
            or set(data) != {
                "version",
                "source_id",
                "revision",
                "backups",
            }
            or type(data["version"]) is not int
            or data["version"] != 1
            or not isinstance(data["backups"], list)
            or not 1 <= len(data["backups"]) <= 2
        ):
            raise BuildInfoError("Invalid bundle structure")

        return cls(
            source_id=data["source_id"],
            revision=data["revision"],
            backups=tuple(
                BrandingBackup.from_dict(item)
                for item in data["backups"]
            ),
        )

    def verify_identity(self, source_id, revision):
        if source_id != self.source_id:
            raise BuildInfoError("Source identity mismatch")

        if revision != self.revision:
            raise BuildInfoError("Revision mismatch")

    def verify_files(self, files):
        expected = {
            backup.filename
            for backup in self.backups
        }

        if (
            not isinstance(files, dict)
            or set(files) != expected
        ):
            raise BuildInfoError("Backup file set mismatch")


def restore_bundle(
    bundle,
    current_files,
    *,
    source_id,
    revision,
):
    if not isinstance(bundle, BrandingBackupBundle):
        raise BuildInfoError("Invalid backup bundle")

    bundle.verify_identity(source_id, revision)
    bundle.verify_files(current_files)

    return {
        backup.filename: restore_branding_backup(
            backup,
            current_files[backup.filename],
        )
        for backup in bundle.backups
    }


def update_bundle(
    bundle,
    current_files,
    replacements,
    *,
    source_id,
    revision,
):
    if not isinstance(bundle, BrandingBackupBundle):
        raise BuildInfoError("Invalid backup bundle")

    bundle.verify_identity(source_id, revision)
    bundle.verify_files(current_files)
    bundle.verify_files(replacements)

    return BrandingBackupBundle(
        source_id=bundle.source_id,
        revision=bundle.revision,
        backups=tuple(
            update_branding_backup(
                backup,
                current_files[backup.filename],
                replacements[backup.filename],
            )
            for backup in bundle.backups
        ),
    )
