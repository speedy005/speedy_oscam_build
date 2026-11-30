"""Common secure release preparation entry point."""

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from pathlib import Path
import os

from installer.download_storage import (
    DownloadStorageError,
    _open_private_directory,
)
from installer.github_tag import (
    GitHubTagError,
    VerifiedTag,
    verify_release_tag,
)
from installer.release_trust import production_trust
from installer.signed_release import (
    SignedRelease,
    SignedReleaseError,
    prepare_signed_release,
)


class SecureReleaseError(ValueError):
    """Secure release preparation rejected."""


@dataclass(frozen=True)
class SecureRelease:
    signed: SignedRelease
    tag: VerifiedTag
    installation_authorized: bool = False


@contextmanager
def prepare_secure_release(
    control_root: Path,
    *,
    installed_version=None,
    expected_version=None,
    expected_commit=None,
    progress=None,
    opener=None,
):
    """Prepare a release using pinned production trust only."""

    if progress is not None and not callable(progress):
        raise SecureReleaseError(
            "Invalid progress callback."
        )

    try:
        trust = production_trust()

        descriptor = _open_private_directory(
            control_root
        )

        os.close(descriptor)

    except (
        SignedReleaseError,
        DownloadStorageError,
        OSError,
    ) as exc:
        raise SecureReleaseError(
            "Secure release preflight failed."
        ) from exc

    def emit(stage):
        if progress is not None:
            progress(stage, None, None)

    first_tag = None

    def check_identity(version, commit):
        nonlocal first_tag

        emit("github_tag_verification")

        first_tag = verify_release_tag(
            version,
            commit,
            opener=opener,
        )

        emit("github_tag_verified")

    with ExitStack() as stack:
        try:
            signed = stack.enter_context(
                prepare_signed_release(
                    control_root,
                    trust=trust,
                    installed_version=installed_version,
                    expected_version=expected_version,
                    expected_commit=expected_commit,
                    progress=progress,
                    opener=opener,
                    identity_check=check_identity,
                )
            )

            if first_tag is None:
                raise SecureReleaseError(
                    "Initial tag verification missing."
                )

            release = signed.prepared.release
            metadata = signed.prepared.metadata

            emit("github_tag_revalidation")

            final_tag = verify_release_tag(
                release.version,
                metadata.commit,
                opener=opener,
            )

            if final_tag != first_tag:
                raise SecureReleaseError(
                    "GitHub tag changed during preparation."
                )

        except (
            SignedReleaseError,
            GitHubTagError,
            OSError,
        ) as exc:
            raise SecureReleaseError(
                "Secure release verification failed."
            ) from exc

        emit("secure_release_verified")

        yield SecureRelease(
            signed=signed,
            tag=final_tag,
        )
