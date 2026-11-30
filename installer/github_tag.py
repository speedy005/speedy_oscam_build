"""Independent GitHub tag resolution."""

from dataclasses import dataclass
import hmac

from app.core.version import RELEASE_REPOSITORY

from installer.github_download import (
    _download,
    DownloadError,
)

from installer.github_release import (
    _decode_document,
    _validate_version,
    _validate_commit,
    GitHubReleaseError,
)


API_ROOT = (
    "https://api.github.com/repos/"
    + RELEASE_REPOSITORY
)

MAX_TAG_BYTES = 128 * 1024
MAX_TAG_DEPTH = 5


class GitHubTagError(ValueError):
    """GitHub tag identity could not be verified."""


@dataclass(frozen=True)
class VerifiedTag:
    version: str
    tag: str
    commit: str
    annotated_depth: int


def tag_reference_url(version):
    _validate_version(version)

    return (
        API_ROOT
        + "/git/ref/tags/v"
        + version
    )


def tag_object_url(sha):
    _validate_commit(sha)

    return API_ROOT + "/git/tags/" + sha


def _read_document(url, opener):
    result = _download(
        url,
        limit=MAX_TAG_BYTES,
        opener=opener,
    )

    return _decode_document(
        result.content,
        MAX_TAG_BYTES,
    )


def _parse_object(value):
    if not isinstance(value, dict):
        raise GitHubTagError(
            "Invalid GitHub object."
        )

    kind = value.get("type")

    if kind not in ("commit", "tag"):
        raise GitHubTagError(
            "Unsupported GitHub object type."
        )

    sha = _validate_commit(value.get("sha"))

    expected_url = (
        API_ROOT
        + ("/git/commits/" if kind == "commit"
           else "/git/tags/")
        + sha
    )

    if value.get("url") != expected_url:
        raise GitHubTagError(
            "Unexpected GitHub object URL."
        )

    return kind, sha


def resolve_release_tag(version, *, opener=None):
    """Resolve a direct or annotated tag to its commit."""

    try:
        url = tag_reference_url(version)

        document = _read_document(
            url, opener
        )

        tag = "v" + version

        if document.get("ref") != (
            "refs/tags/" + tag
        ):
            raise GitHubTagError(
                "Unexpected GitHub tag reference."
            )

        reference_url = API_ROOT + "/git/refs/tags/" + tag

        if document.get("url") not in (url, reference_url):
            raise GitHubTagError(
                "Unexpected GitHub reference URL."
            )

        kind, sha = _parse_object(
            document.get("object")
        )

        visited = set()
        depth = 0

        while kind == "tag":
            if (
                depth >= MAX_TAG_DEPTH
                or sha in visited
            ):
                raise GitHubTagError(
                    "Invalid annotated tag chain."
                )

            visited.add(sha)

            object_url = tag_object_url(sha)

            document = _read_document(
                object_url, opener
            )

            if (
                document.get("sha") != sha
                or document.get("url") != object_url
            ):
                raise GitHubTagError(
                    "Annotated tag identity mismatch."
                )

            if (
                depth == 0
                and document.get("tag") != tag
            ):
                raise GitHubTagError(
                    "Annotated tag name mismatch."
                )

            kind, sha = _parse_object(
                document.get("object")
            )

            depth += 1

        return VerifiedTag(
            version=version,
            tag=tag,
            commit=sha,
            annotated_depth=depth,
        )

    except (
        DownloadError,
        GitHubReleaseError,
        OSError,
    ) as exc:
        raise GitHubTagError(
            "GitHub tag resolution failed."
        ) from exc


def verify_release_tag(
    version,
    expected_commit,
    *,
    opener=None,
):
    """Require the GitHub tag to match the signed commit."""

    try:
        expected = _validate_commit(
            expected_commit
        )

    except ValueError as exc:
        raise GitHubTagError(
            "Invalid expected release commit."
        ) from exc

    result = resolve_release_tag(
        version,
        opener=opener,
    )

    if not hmac.compare_digest(
        result.commit, expected
    ):
        raise GitHubTagError(
            "GitHub tag and signed commit mismatch."
        )

    return result
