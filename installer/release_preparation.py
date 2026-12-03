"""Prepare verified releases without installing or starting them."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import hashlib
import hmac
import os
import tempfile

from installer.download_storage import (
    DownloadStorageError,
    _open_private_directory,
)
from installer.github_download import (
    DownloadError,
    download_latest_release,
    download_release_by_version,
    download_release_asset,
    download_asset_to_storage,
)
from installer.github_release import (
    ARCHIVE_NAME,
    MANIFEST_NAME,
    METADATA_NAME,
    GitHubRelease,
    GitHubReleaseError,
    PublishedMetadata,
    parse_github_release,
    parse_published_metadata,
)
from installer.release_archive import (
    ReleaseArchiveError,
    _validate_digest,
)
from installer.release_verification import (
    ReleaseVerificationError,
    VerifiedRelease,
    verified_release,
)


class ReleasePreparationError(ValueError):
    """Release preparation could not be completed."""


@dataclass(frozen=True)
class PreparedRelease:
    release: GitHubRelease
    metadata: PublishedMetadata
    verified: VerifiedRelease
    installation_authorized: bool = False


@contextmanager
def prepare_release(
    control_root: Path,
    *,
    expected_metadata_sha256: str,
    expected_version=None,
    expected_commit=None,
    use_pinned_tag=False,
    progress=None,
    opener=None,
):
    """Prepare a temporary release using externally trusted metadata."""

    try:
        expected_digest = _validate_digest(
            expected_metadata_sha256
        )

    except ValueError as exc:
        raise ReleasePreparationError(
            "Trusted metadata checksum required."
        ) from exc

    if progress is not None and not callable(progress):
        raise ReleasePreparationError(
            "Invalid progress callback."
        )

    def emit(stage, done=None, total=None):
        if progress is not None:
            progress(stage, done, total)

    def transfer_progress(stage):
        return lambda done, total: emit(
            stage, done, total
        )

    try:
        descriptor = _open_private_directory(
            control_root
        )

        os.close(descriptor)

    except (OSError, DownloadStorageError) as exc:
        raise ReleasePreparationError(
            "Unsafe preparation directory."
        ) from exc

    with tempfile.TemporaryDirectory(
        prefix=".speedy-preparation-",
        dir=control_root,
    ) as temporary:

        workspace = Path(temporary)

        downloads = workspace / "downloads"
        staging = workspace / "staging"

        downloads.mkdir(mode=0o700)
        staging.mkdir(mode=0o700)

        try:
            emit("release_metadata")

            response = (
                download_release_by_version(expected_version, opener=opener)
                if use_pinned_tag else download_latest_release(opener=opener)
            )

            release = parse_github_release(
                response.content
            )

            if (
                expected_version is not None
                and release.version != expected_version
            ):
                raise ReleasePreparationError(
                    "Unexpected published version."
                )

            assets = {
                asset.name: asset
                for asset in release.assets
            }

            emit("published_metadata")

            metadata_response = download_release_asset(
                assets[METADATA_NAME],
                release.version,
                expected_sha256=expected_digest,
                progress=transfer_progress(
                    "published_metadata"
                ),
                opener=opener,
            )

            metadata = parse_published_metadata(
                metadata_response.content,
                release,
            )

            if (
                expected_commit is not None
                and metadata.commit != expected_commit
            ):
                raise ReleasePreparationError(
                    "Unexpected published commit."
                )

            expectation = metadata.expectation

            emit("manifest_download")

            manifest_response = download_release_asset(
                assets[MANIFEST_NAME],
                release.version,
                expected_sha256=(
                    expectation.manifest_sha256
                ),
                progress=transfer_progress(
                    "manifest_download"
                ),
                opener=opener,
            )

            from installer.release_verification import (
                verify_manifest_document,
            )

            verify_manifest_document(
                manifest_response.content,
                expectation,
            )

            emit("archive_download")

            archive = download_asset_to_storage(
                assets[ARCHIVE_NAME],
                release.version,
                downloads,
                expected_sha256=(
                    expectation.archive_sha256
                ),
                progress=transfer_progress(
                    "archive_download"
                ),
                opener=opener,
            )

            if not archive.checksum_verified:
                raise ReleasePreparationError(
                    "Archive checksum not verified."
                )

            emit("release_verification")

        except (
            DownloadError,
            DownloadStorageError,
            GitHubReleaseError,
            ReleaseVerificationError,
            ReleaseArchiveError,
            OSError,
        ) as exc:
            raise ReleasePreparationError(
                "Release preparation failed."
            ) from exc

        # Keep consumer exceptions separate from preparation errors.
        from contextlib import ExitStack

        with ExitStack() as stack:
            try:
                verified = stack.enter_context(
                    verified_release(
                        archive.path,
                        manifest_response.content,
                        expectation,
                        staging_parent=staging,
                    )
                )

            except (
                ReleaseArchiveError,
                ReleaseVerificationError,
                OSError,
            ) as exc:
                raise ReleasePreparationError(
                    "Final release verification failed."
                ) from exc

            emit("release_verified")

            yield PreparedRelease(
                release=release,
                metadata=metadata,
                verified=verified,
            )
