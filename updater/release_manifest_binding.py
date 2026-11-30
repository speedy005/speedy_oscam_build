"""Bind release manifests to local release identity evidence."""

from dataclasses import dataclass
import hashlib
import hmac

from installer.release_manifest import (
    ReleaseManifest,
    MAX_MANIFEST_BYTES,
    parse_manifest,
    manifest_bytes,
)

from updater.release_identity import (
    ReleaseIdentity,
    ReleaseUpdateDecision,
    validate_release_identity,
    compare_release_identities,
)

from updater.manifest_comparison import (
    ManifestComparison,
    compare_release_manifests,
)


class ReleaseManifestBindingError(ValueError):
    """Invalid or inconsistent release manifest binding."""


@dataclass(frozen=True)
class BoundReleaseManifest:
    identity: ReleaseIdentity
    manifest: ReleaseManifest
    document_sha256: str
    manifest_hash_verified: bool = True
    manifest_version_verified: bool = True
    release_authentication_verified: bool = False
    installed_files_verified: bool = False
    update_authorized: bool = False
    production_authorized: bool = False


@dataclass(frozen=True)
class BoundUpdateComparison:
    installed: BoundReleaseManifest
    available: BoundReleaseManifest
    decision: ReleaseUpdateDecision
    comparison: ManifestComparison
    status: str
    action: str
    manifest_binding_verified: bool = True
    update_candidate: bool = False
    release_authentication_verified: bool = False
    installed_files_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def bind_release_manifest(identity, document):
    """Verify the exact canonical manifest document and version."""

    validate_release_identity(identity)

    if (
        not isinstance(document, bytes)
        or not 0 < len(document) <= MAX_MANIFEST_BYTES
    ):
        raise ReleaseManifestBindingError(
            "Invalid release manifest document."
        )

    digest = hashlib.sha256(document).hexdigest()

    if not hmac.compare_digest(
        digest,
        identity.manifest_sha256,
    ):
        raise ReleaseManifestBindingError(
            "Release manifest checksum mismatch."
        )

    try:
        manifest = parse_manifest(document)

        canonical = manifest_bytes(manifest)

    except (ValueError, TypeError, RecursionError) as exc:
        raise ReleaseManifestBindingError(
            "Invalid release manifest."
        ) from exc

    if canonical != document:
        raise ReleaseManifestBindingError(
            "Noncanonical release manifest."
        )

    if manifest.version != identity.version:
        raise ReleaseManifestBindingError(
            "Release manifest version mismatch."
        )

    return BoundReleaseManifest(
        identity=identity,
        manifest=manifest,
        document_sha256=digest,
    )


def compare_bound_release_documents(
    installed_identity,
    installed_document,
    available_identity,
    available_document,
    *,
    channel="stable",
):
    """Compare bound documents without authorizing an update."""

    installed = bind_release_manifest(
        installed_identity,
        installed_document,
    )

    available = bind_release_manifest(
        available_identity,
        available_document,
    )

    decision = compare_release_identities(
        installed.identity,
        available.identity,
        channel=channel,
    )

    comparison = compare_release_manifests(
        installed.manifest,
        available.manifest,
        channel=channel,
    )

    status = decision.status
    action = decision.action

    if (
        status == "up_to_date"
        and comparison.changed_count != 0
    ):
        raise ReleaseManifestBindingError(
            "Identical release has different file inventory."
        )

    if (
        status == "update_available"
        and comparison.changed_count == 0
    ):
        status = "release_conflict"
        action = "blocked"

    return BoundUpdateComparison(
        installed=installed,
        available=available,
        decision=decision,
        comparison=comparison,
        status=status,
        action=action,
        update_candidate=(
            status == "update_available"
        ),
    )
