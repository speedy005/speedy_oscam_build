"""Authenticated preparation of signed standalone releases."""

from contextlib import contextmanager
from dataclasses import dataclass
import hmac

from installer import github_release as policy
from installer.github_download import (
    download_latest_release,
    download_release_by_version,
    download_release_asset,
    _download,
    DownloadError,
)
from installer.github_release import (
    ReleaseAsset,
    GitHubReleaseError,
    parse_github_release,
    parse_published_metadata,
    _decode_document,
    _asset_url,
    _validate_version,
    _validate_commit,
)
from installer.release_authentication import (
    SIGNATURE_BYTES,
    AuthenticatedMetadata,
    ReleaseAuthenticationError,
    authenticate_metadata,
    public_key_fingerprint,
)
from installer.release_archive import _validate_digest
from installer.release_preparation import (
    PreparedRelease,
    ReleasePreparationError,
    prepare_release,
)


SIGNATURE_NAME = "release-metadata.sig"


class SignedReleaseError(ValueError):
    """Signed release rejected."""


@dataclass(frozen=True)
class ReleaseTrust:
    public_key: bytes
    fingerprint: str


@dataclass(frozen=True)
class SignedRelease:
    prepared: PreparedRelease
    authentication: AuthenticatedMetadata
    installation_authorized: bool = False


def validate_trust(trust):
    if not isinstance(trust, ReleaseTrust):
        raise SignedReleaseError(
            "Release trust configuration required."
        )

    try:
        actual = public_key_fingerprint(
            trust.public_key
        )

        expected = _validate_digest(
            trust.fingerprint
        )

    except ValueError as exc:
        raise SignedReleaseError(
            "Invalid release trust configuration."
        ) from exc

    if not hmac.compare_digest(actual, expected):
        raise SignedReleaseError(
            "Release trust fingerprint mismatch."
        )

    return ReleaseTrust(
        public_key=trust.public_key,
        fingerprint=expected,
    )


def parse_signature_asset(raw, release):
    data = _decode_document(
        raw, policy.MAX_API_BYTES
    )

    # Revalidate the API document and its release identity.
    if parse_github_release(raw) != release:
        raise SignedReleaseError(
            "Release identity mismatch."
        )

    candidates = [
        asset for asset in data["assets"]
        if asset.get("name") == SIGNATURE_NAME
    ]

    if len(candidates) != 1:
        raise SignedReleaseError(
            "Exactly one release signature required."
        )

    asset = candidates[0]

    if asset.get("state") != "uploaded":
        raise SignedReleaseError(
            "Release signature unavailable."
        )

    size = asset.get("size")

    if (
        type(size) is not int
        or size != SIGNATURE_BYTES
    ):
        raise SignedReleaseError(
            "Invalid release signature size."
        )

    url = _asset_url(
        release.tag, SIGNATURE_NAME
    )

    if asset.get("browser_download_url") != url:
        raise SignedReleaseError(
            "Unexpected release signature URL."
        )

    return ReleaseAsset(
        name=SIGNATURE_NAME,
        url=url,
        size=size,
    )


def download_signature(
    asset, version, *, opener=None
):
    _validate_version(version)

    if (
        not isinstance(asset, ReleaseAsset)
        or asset.name != SIGNATURE_NAME
        or type(asset.size) is not int
        or asset.size != SIGNATURE_BYTES
        or asset.url != _asset_url(
            "v" + version, SIGNATURE_NAME
        )
    ):
        raise SignedReleaseError(
            "Invalid signature asset."
        )

    return _download(
        asset.url,
        limit=SIGNATURE_BYTES,
        expected_size=SIGNATURE_BYTES,
        opener=opener,
    )


@contextmanager
def prepare_signed_release(
    control_root,
    *,
    trust,
    installed_version=None,
    expected_version=None,
    expected_commit=None,
    progress=None,
    opener=None,
    identity_check=None,
):
    """Authenticate metadata before preparing a release."""

    trust = validate_trust(trust)

    if identity_check is not None and not callable(
        identity_check
    ):
        raise SignedReleaseError(
            "Invalid release identity callback."
        )

    try:
        if installed_version is not None:
            _validate_version(installed_version)

        if expected_version is not None:
            _validate_version(expected_version)

        if expected_commit is not None:
            _validate_commit(expected_commit)

    except ValueError as exc:
        raise SignedReleaseError(
            "Invalid expected release identity."
        ) from exc

    if progress is not None and not callable(progress):
        raise SignedReleaseError(
            "Invalid progress callback."
        )

    def emit(stage):
        if progress is not None:
            progress(stage, None, None)

    try:
        emit("signed_release_metadata")

        response = (
            download_latest_release(opener=opener)
            if expected_version is None
            else download_release_by_version(expected_version, opener=opener)
        )

        release = parse_github_release(
            response.content
        )

        if (
            expected_version is not None
            and release.version != expected_version
        ):
            raise SignedReleaseError(
                "Unexpected release version."
            )

        if installed_version is not None:
            current = _validate_version(
                installed_version
            )

            available = _validate_version(
                release.version
            )

            if available <= current:
                raise SignedReleaseError(
                    "Release is not newer than installation."
                )

        signature_asset = parse_signature_asset(
            response.content,
            release,
        )

        assets = {
            asset.name: asset
            for asset in release.assets
        }

        emit("signature_download")

        signature = download_signature(
            signature_asset,
            release.version,
            opener=opener,
        )

        emit("signed_metadata_download")

        metadata_response = download_release_asset(
            assets[policy.METADATA_NAME],
            release.version,
            opener=opener,
        )

        emit("signature_verification")

        authenticated = authenticate_metadata(
            metadata_response.content,
            signature.content,
            trust.public_key,
            trusted_fingerprint=trust.fingerprint,
        )

        metadata = parse_published_metadata(
            authenticated.content,
            release,
        )

        if (
            expected_commit is not None
            and metadata.commit != expected_commit
        ):
            raise SignedReleaseError(
                "Unexpected signed release commit."
            )

        emit("signature_verified")

        if identity_check is not None:
            identity_check(
                release.version,
                metadata.commit,
            )

    except (
        DownloadError,
        GitHubReleaseError,
        ReleaseAuthenticationError,
        OSError,
    ) as exc:
        raise SignedReleaseError(
            "Release authentication failed."
        ) from exc

    # The existing preparation chain independently verifies
    # the authenticated digest, version and commit again.
    from contextlib import ExitStack

    with ExitStack() as stack:
        try:
            prepared = stack.enter_context(
                prepare_release(
                    control_root,
                    expected_metadata_sha256=(
                        authenticated.sha256
                    ),
                    expected_version=release.version,
                    expected_commit=metadata.commit,
                    use_pinned_tag=expected_version is not None,
                    progress=progress,
                    opener=opener,
                )
            )

        except ReleasePreparationError as exc:
            raise SignedReleaseError(
                "Signed release preparation failed."
            ) from exc

        if prepared.release != release:
            raise SignedReleaseError(
                "Release changed during preparation."
            )

        if prepared.metadata != metadata:
            raise SignedReleaseError(
                "Metadata changed during preparation."
            )

        emit("signed_release_verified")

        yield SignedRelease(
            prepared=prepared,
            authentication=authenticated,
        )


def verify_authenticated_release_identity(evidence):
    """Independently verify signed release metadata bindings.

    This verifies metadata identity, not installation execution,
    current filesystem integrity or production authorization.
    """

    from installer.release_authentication import (
        reauthenticate_production_metadata,
    )
    from installer.github_release import (
        GitHubRelease,
        PublishedMetadata,
    )
    from installer.release_verification import (
        VerifiedRelease,
        ReleaseExpectation,
        validate_expectation,
    )

    if type(evidence) is not SignedRelease:
        raise SignedReleaseError(
            "Exact signed release required."
        )

    if evidence.installation_authorized is not False:
        raise SignedReleaseError(
            "Unsupported release authorization."
        )

    prepared = evidence.prepared

    if type(prepared) is not PreparedRelease:
        raise SignedReleaseError(
            "Exact prepared release required."
        )

    if prepared.installation_authorized is not False:
        raise SignedReleaseError(
            "Unsupported preparation authorization."
        )

    if (
        type(prepared.release) is not GitHubRelease
        or type(prepared.metadata) is not PublishedMetadata
        or type(prepared.verified) is not VerifiedRelease
        or type(prepared.metadata.expectation)
            is not ReleaseExpectation
        or type(prepared.verified.expectation)
            is not ReleaseExpectation
    ):
        raise SignedReleaseError(
            "Invalid release evidence structure."
        )

    try:
        authentication = reauthenticate_production_metadata(
            evidence.authentication
        )

        metadata = parse_published_metadata(
            authentication.content,
            prepared.release,
        )

        if metadata != prepared.metadata:
            raise SignedReleaseError(
                "Authenticated release metadata mismatch."
            )

        expectation = validate_expectation(
            metadata.expectation
        )

        if expectation != prepared.verified.expectation:
            raise SignedReleaseError(
                "Verified release expectation mismatch."
            )

        if (
            prepared.release.version != expectation.version
            or prepared.release.tag != "v" + expectation.version
            or prepared.verified.manifest.version
                != expectation.version
        ):
            raise SignedReleaseError(
                "Authenticated release version mismatch."
            )

    except SignedReleaseError:
        raise

    except ValueError as exc:
        raise SignedReleaseError(
            "Independent release authentication failed."
        ) from exc

    return metadata


def verify_authenticated_release_inventory(evidence):
    """Reverify authenticated manifest and current release files.

    Only the prepared release tree is verified here.
    No installation or production authorization is granted.
    """

    import hashlib
    import hmac

    from installer.release_manifest import (
        ReleaseManifest,
        manifest_bytes,
        verify_manifest,
    )

    metadata = verify_authenticated_release_identity(
        evidence
    )

    verified = evidence.prepared.verified
    manifest = verified.manifest

    if type(manifest) is not ReleaseManifest:
        raise SignedReleaseError(
            "Exact release manifest required."
        )

    try:
        expected_digest = metadata.expectation.manifest_sha256

        actual_digest = hashlib.sha256(
            manifest_bytes(manifest)
        ).hexdigest()

        if not hmac.compare_digest(
            actual_digest,
            expected_digest,
        ):
            raise SignedReleaseError(
                "Authenticated manifest digest mismatch."
            )

        actual = verify_manifest(
            verified.root,
            manifest,
        )

        inventory_digest = hashlib.sha256(
            manifest_bytes(actual)
        ).hexdigest()

        if not hmac.compare_digest(
            inventory_digest,
            expected_digest,
        ):
            raise SignedReleaseError(
                "Authenticated inventory digest mismatch."
            )

        if (
            verify_authenticated_release_identity(evidence)
            != metadata
        ):
            raise SignedReleaseError(
                "Authenticated release identity changed."
            )

    except SignedReleaseError:
        raise

    except (ValueError, OSError) as exc:
        raise SignedReleaseError(
            "Authenticated release inventory rejected."
        ) from exc

    return actual


def verify_authenticated_installation_inventory(
    evidence,
    layout,
    marker_evidence,
):
    """Bind authenticated release files to an existing managed tree.

    The original marker evidence must be supplied by the caller.
    Never capture a replacement baseline during verification.
    This does not verify environment execution or authorize startup.
    """

    import hashlib
    import hmac

    from app.core.installation_layout import InstallationLayout

    from installer.release_manifest import manifest_bytes

    from updater.isolated_release_exchange import (
        _verify_transaction_marker_identity,
        _verify_transaction_managed_inventory,
    )

    if type(layout) is not InstallationLayout:
        raise SignedReleaseError(
            "Exact installation layout required."
        )

    try:
        _verify_transaction_marker_identity(
            layout,
            marker_evidence,
        )

        metadata = verify_authenticated_release_identity(
            evidence
        )

        manifest = verify_authenticated_release_inventory(
            evidence
        )

        expected_digest = metadata.expectation.manifest_sha256

        _verify_transaction_marker_identity(
            layout,
            marker_evidence,
        )

        actual = _verify_transaction_managed_inventory(
            layout,
            manifest,
            marker_evidence,
        )

        actual_digest = hashlib.sha256(
            manifest_bytes(actual)
        ).hexdigest()

        if not hmac.compare_digest(
            actual_digest,
            expected_digest,
        ):
            raise SignedReleaseError(
                "Installed manifest digest mismatch."
            )

        if (
            verify_authenticated_release_identity(evidence)
            != metadata
        ):
            raise SignedReleaseError(
                "Authenticated release identity changed."
            )

        _verify_transaction_marker_identity(
            layout,
            marker_evidence,
        )

    except SignedReleaseError:
        raise

    except (ValueError, OSError) as exc:
        raise SignedReleaseError(
            "Authenticated installation inventory rejected."
        ) from exc

    return actual
