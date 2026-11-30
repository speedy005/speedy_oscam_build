"""Bind dependency documents to a verified release manifest."""

from dataclasses import dataclass
import hashlib
import hmac

from installer.release_manifest import ReleaseManifest

from installer.dependency_lock import (
    DependencyLockError,
    plan_locked_dependencies,
)


REQUIREMENTS_NAME = "requirements.txt"
LOCK_NAME = "requirements.lock"


class InstallationTrustError(ValueError):
    """Missing or inconsistent release dependency evidence."""


@dataclass(frozen=True)
class VerifiedDependencyDocuments:
    version: str
    requirements: bytes
    lock_document: bytes
    requirements_sha256: str
    lock_sha256: str
    canonical_lock: bytes
    manifest_binding_verified: bool = True
    release_authentication_verified: bool = False
    installation_authorized: bool = False
    network_authorized: bool = False


def verify_dependency_documents(
    manifest,
    requirements,
    lock_document,
):
    """Match dependency documents against release manifest entries.

    Manifest authentication must be established independently.
    This function does not grant installation authorization.
    """

    if not isinstance(manifest, ReleaseManifest):
        raise InstallationTrustError(
            "Release manifest required."
        )

    try:
        plan = plan_locked_dependencies(
            requirements,
            lock_document,
        )

    except DependencyLockError as exc:
        raise InstallationTrustError(
            "Invalid dependency documents."
        ) from exc

    entries = {}

    for entry in manifest.files:
        if entry.path in entries:
            raise InstallationTrustError(
                "Duplicate manifest entry."
            )

        entries[entry.path] = entry

    def verify_document(name, content):
        entry = entries.get(name)

        if entry is None:
            raise InstallationTrustError(
                "Missing release dependency document: "
                + name
            )

        if entry.size != len(content):
            raise InstallationTrustError(
                "Dependency document size mismatch: "
                + name
            )

        digest = hashlib.sha256(
            content
        ).hexdigest()

        if not isinstance(entry.sha256, str):
            raise InstallationTrustError(
                "Invalid manifest digest."
            )

        if not hmac.compare_digest(
            digest,
            entry.sha256,
        ):
            raise InstallationTrustError(
                "Dependency document SHA256 mismatch: "
                + name
            )

        return digest

    requirements_digest = verify_document(
        REQUIREMENTS_NAME,
        requirements,
    )

    lock_digest = verify_document(
        LOCK_NAME,
        lock_document,
    )

    if (
        requirements_digest
            != plan.requirements_sha256
        or lock_digest != plan.lock.sha256
    ):
        raise InstallationTrustError(
            "Dependency plan identity mismatch."
        )

    return VerifiedDependencyDocuments(
        version=manifest.version,
        requirements=requirements,
        lock_document=lock_document,
        requirements_sha256=requirements_digest,
        lock_sha256=lock_digest,
        canonical_lock=plan.canonical_document,
    )
