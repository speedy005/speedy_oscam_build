"""Integrity-checked branding snapshots."""

from dataclasses import dataclass
from hashlib import sha256
import base64
import binascii
import hmac
import re

from .settings import BuildInfoError


MAX_SOURCE_BYTES = 16 * 1024 * 1024

ALLOWED_FILES = frozenset({
    "oscam.c",
    "webif/status/status.html",
})


def validate_content(content):
    if (
        not isinstance(content, bytes)
        or not content
        or len(content) > MAX_SOURCE_BYTES
    ):
        raise BuildInfoError("Invalid backup content")


def digest(content):
    return sha256(content).hexdigest()


@dataclass(frozen=True)
class BrandingBackup:
    filename: str
    original: bytes
    original_sha256: str
    branded_sha256: str

    def __post_init__(self):
        if (
            not isinstance(self.filename, str)
            or self.filename not in ALLOWED_FILES
        ):
            raise BuildInfoError("Invalid backup filename")

        validate_content(self.original)

        for value in (
            self.original_sha256,
            self.branded_sha256,
        ):
            if (
                not isinstance(value, str)
                or re.fullmatch(r"[0-9a-f]{64}", value) is None
            ):
                raise BuildInfoError("Invalid backup checksum")

        if not hmac.compare_digest(
            digest(self.original),
            self.original_sha256,
        ):
            raise BuildInfoError("Backup checksum mismatch")

    def to_dict(self):
        return {
            "version": 1,
            "filename": self.filename,
            "original": base64.b64encode(
                self.original
            ).decode("ascii"),
            "original_sha256": self.original_sha256,
            "branded_sha256": self.branded_sha256,
        }

    @classmethod
    def from_dict(cls, data):
        expected = {
            "version",
            "filename",
            "original",
            "original_sha256",
            "branded_sha256",
        }

        if (
            not isinstance(data, dict)
            or set(data) != expected
            or type(data["version"]) is not int
            or data["version"] != 1
        ):
            raise BuildInfoError("Invalid backup structure")

        encoded = data["original"]

        if (
            not isinstance(encoded, str)
            or len(encoded) > 4 * (
                (MAX_SOURCE_BYTES + 2) // 3
            )
        ):
            raise BuildInfoError("Invalid encoded backup")

        try:
            original = base64.b64decode(
                encoded, validate=True
            )
        except (ValueError, binascii.Error) as exc:
            raise BuildInfoError(
                "Invalid backup encoding"
            ) from exc

        return cls(
            filename=data["filename"],
            original=original,
            original_sha256=data["original_sha256"],
            branded_sha256=data["branded_sha256"],
        )


def create_branding_backup(filename, original, branded):
    validate_content(original)
    validate_content(branded)

    return BrandingBackup(
        filename=filename,
        original=original,
        original_sha256=digest(original),
        branded_sha256=digest(branded),
    )


def restore_branding_backup(backup, current):
    if not isinstance(backup, BrandingBackup):
        raise BuildInfoError("Invalid backup")

    validate_content(current)

    if not hmac.compare_digest(
        digest(current),
        backup.branded_sha256,
    ):
        raise BuildInfoError(
            "Source changed since branding"
        )

    return backup.original


def update_branding_backup(backup, current, replacement):
    original = restore_branding_backup(
        backup, current
    )

    return create_branding_backup(
        backup.filename,
        original,
        replacement,
    )
