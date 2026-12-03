"""Bounded HTTPS downloads for standalone GitHub releases."""

from dataclasses import dataclass
import hashlib
import http.client
import hmac
import ssl
import time
from urllib.parse import urlsplit
from urllib.request import (
    Request,
    HTTPSHandler,
    HTTPRedirectHandler,
    ProxyHandler,
    build_opener,
)

from installer.github_release import (
    ASSET_LIMITS,
    GITHUB_API_URL,
    MAX_API_BYTES,
    ReleaseAsset,
    _asset_url,
    _validate_version,
)
from installer.release_archive import _validate_digest


CONNECT_TIMEOUT = 15
TOTAL_TIMEOUT = 180
MAX_REDIRECTS = 3
CHUNK_SIZE = 128 * 1024

REDIRECT_HOSTS = frozenset({
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
})


class DownloadError(ValueError):
    """Download failed or violated the transport policy."""


@dataclass(frozen=True)
class DownloadResult:
    content: bytes
    size: int
    sha256: str
    checksum_verified: bool


def _validate_https(url):
    if (
        not isinstance(url, str)
        or not url
        or len(url) > 16384
        or any(ord(char) <= 32 for char in url)
        or chr(92) in url
    ):
        raise DownloadError("Invalid download URL.")

    try:
        parts = urlsplit(url)

        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.port not in (None, 443)
            or parts.fragment
        ):
            raise DownloadError("Unsafe HTTPS URL.")

    except ValueError as exc:
        raise DownloadError("Invalid HTTPS URL.") from exc

    return parts


def validate_redirect(original, destination):
    source = _validate_https(original)
    target = _validate_https(destination)

    if (
        source.hostname not in (
            {"github.com"} | REDIRECT_HOSTS
        )
        or target.hostname not in REDIRECT_HOSTS
        or not target.path.startswith("/")
        or target.path == "/"
    ):
        raise DownloadError(
            "Unapproved download redirect."
        )

    return destination


class ProtectedRedirectHandler(HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS
    max_repeats = 1

    def redirect_request(
        self, req, fp, code, msg, headers, newurl
    ):
        validate_redirect(req.full_url, newurl)

        return super().redirect_request(
            req, fp, code, msg, headers, newurl
        )


def _create_opener():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2

    return build_opener(
        ProxyHandler({}),
        HTTPSHandler(context=context),
        ProtectedRedirectHandler(),
    )


def _download(
    url,
    *,
    limit,
    expected_size=None,
    expected_sha256=None,
    progress=None,
    opener=None,
    storage=None,
):
    original = _validate_https(url)

    if original.hostname not in (
        "api.github.com",
        "github.com",
    ):
        raise DownloadError("Unapproved download host.")

    if type(limit) is not int or limit <= 0:
        raise DownloadError("Invalid download limit.")

    if expected_size is not None and (
        type(expected_size) is not int
        or not 0 < expected_size <= limit
    ):
        raise DownloadError("Invalid expected size.")

    if progress is not None and not callable(progress):
        raise DownloadError("Invalid progress callback.")

    expected = None

    if expected_sha256 is not None:
        try:
            expected = _validate_digest(expected_sha256)

        except ValueError as exc:
            raise DownloadError(
                "Invalid expected checksum."
            ) from exc

    if storage is not None and (
        not callable(storage)
        or expected_size is None
    ):
        raise DownloadError("Invalid streaming storage.")

    if opener is None:
        opener = _create_opener()

    request = Request(
        url,
        headers={
            "User-Agent": "Speedy-OSCam-Build",
            "Accept": (
                "application/vnd.github+json"
                if original.hostname == "api.github.com"
                else "application/octet-stream"
            ),
            "Accept-Encoding": "identity",
        },
        method="GET",
    )

    deadline = time.monotonic() + TOTAL_TIMEOUT
    digest = hashlib.sha256()
    content = bytearray()

    def check_deadline():
        if time.monotonic() >= deadline:
            raise DownloadError(
                "Download time limit exceeded."
            )

    try:
        with opener.open(
            request,
            timeout=CONNECT_TIMEOUT,
        ) as response:

            check_deadline()

            if response.getcode() != 200:
                raise DownloadError(
                    "Unexpected HTTP response."
                )

            final_url = response.geturl()

            if final_url != url:
                validate_redirect(url, final_url)

            encoding = response.headers.get(
                "Content-Encoding", "identity"
            )

            if encoding.lower() != "identity":
                raise DownloadError(
                    "Unexpected content encoding."
                )

            lengths = response.headers.get_all(
                "Content-Length", []
            )

            if len(lengths) > 1:
                raise DownloadError(
                    "Ambiguous content length."
                )

            declared = None

            if lengths:
                value = lengths[0]

                if (
                    not value.isascii()
                    or not value.isdecimal()
                    or len(value) > 12
                ):
                    raise DownloadError(
                        "Invalid content length."
                    )

                declared = int(value)

                if not 0 < declared <= limit:
                    raise DownloadError(
                        "Content length exceeds limit."
                    )

                if (
                    expected_size is not None
                    and declared != expected_size
                ):
                    raise DownloadError(
                        "Declared size mismatch."
                    )

            target_size = (
                expected_size
                if expected_size is not None
                else declared
            )

            if storage is not None:
                def chunks():
                    received = 0

                    while True:
                        check_deadline()

                        chunk = response.read(
                            min(
                                CHUNK_SIZE,
                                expected_size - received + 1,
                            )
                        )

                        check_deadline()

                        if not isinstance(chunk, bytes):
                            raise DownloadError(
                                "Invalid response content."
                            )

                        if not chunk:
                            break

                        received += len(chunk)

                        if received > expected_size:
                            raise DownloadError(
                                "Download exceeds expected size."
                            )

                        yield chunk

                    if received != expected_size:
                        raise DownloadError(
                            "Incomplete download."
                        )

                    check_deadline()

                return storage(chunks())

            if progress is not None:
                progress(0, target_size)

            while True:
                check_deadline()

                remaining = limit - len(content)

                chunk = response.read(
                    min(CHUNK_SIZE, remaining + 1)
                )

                check_deadline()

                if not isinstance(chunk, bytes):
                    raise DownloadError(
                        "Invalid response content."
                    )

                if not chunk:
                    break

                if len(chunk) > remaining:
                    raise DownloadError(
                        "Download size limit exceeded."
                    )

                if (
                    target_size is not None
                    and len(content) + len(chunk) > target_size
                ):
                    raise DownloadError(
                        "Download exceeds expected size."
                    )

                content.extend(chunk)
                digest.update(chunk)

                if progress is not None:
                    progress(len(content), target_size)

            if not content:
                raise DownloadError("Empty download.")

            if (
                target_size is not None
                and len(content) != target_size
            ):
                raise DownloadError(
                    "Incomplete download."
                )

            actual = digest.hexdigest()

            if expected is not None and not hmac.compare_digest(
                actual, expected
            ):
                raise DownloadError(
                    "Download SHA256 mismatch."
                )

            return DownloadResult(
                content=bytes(content),
                size=len(content),
                sha256=actual,
                checksum_verified=expected is not None,
            )

    except (OSError, EOFError, http.client.HTTPException) as exc:
        raise DownloadError(
            "HTTPS download failed."
        ) from exc


def download_latest_release(*, opener=None):
    """Fetch bounded release API metadata."""

    return _download(
        GITHUB_API_URL,
        limit=MAX_API_BYTES,
        opener=opener,
    )


def download_release_by_version(version, *, opener=None):
    """Fetch metadata for a stable tag in the configured repository."""
    _validate_version(version)
    endpoint = GITHUB_API_URL.removesuffix("/latest") + "/tags/v" + version
    return _download(endpoint, limit=MAX_API_BYTES, opener=opener)


def download_release_asset(
    asset,
    version,
    *,
    expected_sha256=None,
    progress=None,
    opener=None,
):
    """Fetch only an approved asset from the fixed repository."""

    if not isinstance(asset, ReleaseAsset):
        raise DownloadError("Invalid release asset.")

    _validate_version(version)

    if asset.name not in ASSET_LIMITS:
        raise DownloadError("Unsupported release asset.")

    if asset.url != _asset_url(
        "v" + version, asset.name
    ):
        raise DownloadError("Unexpected release asset URL.")

    return _download(
        asset.url,
        limit=ASSET_LIMITS[asset.name],
        expected_size=asset.size,
        expected_sha256=expected_sha256,
        progress=progress,
        opener=opener,
    )



def download_asset_to_storage(
    asset,
    version,
    root,
    *,
    expected_sha256,
    progress=None,
    opener=None,
):
    """Stream an approved asset into protected local storage."""

    from installer.download_storage import store_download

    if not isinstance(asset, ReleaseAsset):
        raise DownloadError("Invalid release asset.")

    _validate_version(version)

    if asset.name not in ASSET_LIMITS:
        raise DownloadError("Unsupported release asset.")

    if asset.url != _asset_url(
        "v" + version, asset.name
    ):
        raise DownloadError("Unexpected release asset URL.")

    if expected_sha256 is None:
        raise DownloadError(
            "Streaming download requires expected checksum."
        )

    def storage(chunks):
        return store_download(
            root,
            asset.name,
            chunks,
            expected_size=asset.size,
            expected_sha256=expected_sha256,
            progress=progress,
        )

    return _download(
        asset.url,
        limit=ASSET_LIMITS[asset.name],
        expected_size=asset.size,
        expected_sha256=expected_sha256,
        progress=progress,
        opener=opener,
        storage=storage,
    )
