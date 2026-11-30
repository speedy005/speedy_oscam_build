"""Read-only authenticated program inventory binding.

This module does not grant installation or execution authorization.
"""

import hashlib
import hmac

from installer import signed_release

from installer.release_manifest import (
    ReleaseManifest,
    manifest_bytes,
)

from app.core.installation_layout import (
    InstallationLayout,
)


class AuthenticatedProgramBindingError(ValueError):
    """Authenticated program evidence is inconsistent."""


def verify_authenticated_program_binding(
    evidence,
    layout,
    marker_evidence,
):
    """Verify source and target against one authenticated manifest."""

    if type(evidence) is not signed_release.SignedRelease:
        raise AuthenticatedProgramBindingError(
            "Exact signed release required."
        )

    if type(layout) is not InstallationLayout:
        raise AuthenticatedProgramBindingError(
            "Exact installation layout required."
        )

    if evidence.installation_authorized is not False:
        raise AuthenticatedProgramBindingError(
            "Unexpected release authorization."
        )

    metadata = (
        signed_release.verify_authenticated_release_identity(
            evidence
        )
    )

    original = (
        signed_release.verify_authenticated_release_inventory(
            evidence
        )
    )

    if type(original) is not ReleaseManifest:
        raise AuthenticatedProgramBindingError(
            "Exact authenticated manifest required."
        )

    original_bytes = manifest_bytes(original)

    digest = hashlib.sha256(
        original_bytes
    ).hexdigest()

    if not hmac.compare_digest(
        digest,
        metadata.expectation.manifest_sha256,
    ):
        raise AuthenticatedProgramBindingError(
            "Original manifest digest mismatch."
        )

    installed = (
        signed_release.verify_authenticated_installation_inventory(
            evidence,
            layout,
            marker_evidence,
        )
    )

    if (
        type(installed) is not ReleaseManifest
        or installed != original
        or manifest_bytes(installed) != original_bytes
    ):
        raise AuthenticatedProgramBindingError(
            "Authenticated program inventory mismatch."
        )

    repeated = (
        signed_release.verify_authenticated_installation_inventory(
            evidence,
            layout,
            marker_evidence,
        )
    )

    if (
        type(repeated) is not ReleaseManifest
        or repeated != original
        or manifest_bytes(repeated) != original_bytes
    ):
        raise AuthenticatedProgramBindingError(
            "Authenticated program inventory changed."
        )

    final_metadata = (
        signed_release.verify_authenticated_release_identity(
            evidence
        )
    )

    if final_metadata != metadata:
        raise AuthenticatedProgramBindingError(
            "Authenticated release identity changed."
        )

    if evidence.installation_authorized is not False:
        raise AuthenticatedProgramBindingError(
            "Release authorization changed."
        )

    return digest
