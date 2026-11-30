"""Independent catalog-based toolchain downloads."""

import re

from dataclasses import dataclass

from .download_catalog import ToolchainDownload

from app.services.download_engine.providers import (
    select_provider_policy,
)

from app.services.download_engine.service import (
    VerifiedDownload,
    download_verified_archive,
)


class ToolchainDownloadError(ValueError):
    pass


class ToolchainDownloadUnavailable(
    ToolchainDownloadError
):
    pass


@dataclass(frozen=True)
class ToolchainDownloadResult:
    toolchain_id: str
    version: str
    provider: str
    download: VerifiedDownload


def select_download(toolchain_id, catalog):
    if (
        not isinstance(toolchain_id, str)
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",
            toolchain_id,
        )
        or ".." in toolchain_id
    ):
        raise ToolchainDownloadError(
            "Invalid toolchain ID."
        )

    matches = []

    for entry in catalog:
        if not isinstance(entry, ToolchainDownload):
            raise ToolchainDownloadError(
                "Invalid catalog entry."
            )

        if entry.toolchain_id == toolchain_id:
            matches.append(entry)

    if not matches:
        raise ToolchainDownloadUnavailable(
            f"No independent download available "
            f"for toolchain: {toolchain_id}"
        )

    if len(matches) != 1:
        raise ToolchainDownloadError(
            "Ambiguous toolchain download."
        )

    return matches[0]


def download_toolchain_archive(
    toolchain_id,
    directory,
    *,
    catalog,
    provider_policies,
    resolver,
    transport,
    control=None,
    on_progress=None,
):
    entry = select_download(
        toolchain_id,
        catalog,
    )

    policy = select_provider_policy(
        entry.provider,
        provider_policies,
    )

    result = download_verified_archive(
        entry.url,
        directory,
        entry.filename,
        expected_size=entry.size_bytes,
        expected_sha256=entry.sha256,
        resolver=resolver,
        transport=transport,
        provider_policy=policy,
        control=control,
        on_progress=on_progress,
    )

    return ToolchainDownloadResult(
        toolchain_id=entry.toolchain_id,
        version=entry.version,
        provider=entry.provider,
        download=result,
    )



@dataclass(frozen=True)
class OriginalToolchainDownloadResult:
    toolchain_id: str
    provider: str
    download: VerifiedDownload
    original_md5_verified: bool
    provider_sha256_verified: bool
    verification_method: str


def download_original_toolchain_archive(
    toolchain_id,
    directory,
    *,
    size_bytes,
    provider_policies,
    resolver,
    transport,
    control=None,
    on_progress=None, expected_original_entry=None,
):
    """Download using the pinned original MD5 reference."""
    from .download_catalog import (
        load_download_catalog,
        select_original_download,
    )

    # Never bypass an existing SHA256 catalog reference.
    catalog = load_download_catalog()

    if any(
        entry.toolchain_id.casefold() == toolchain_id.casefold()
        for entry in catalog
    ):
        raise ToolchainDownloadError(
            "SHA256 catalog entry takes precedence."
        )

    entry = select_original_download(
        toolchain_id,
        size_bytes=size_bytes,
    )

    if (
        expected_original_entry is not None
        and entry != expected_original_entry
    ):
        raise ValueError(
            "Original download approval changed."
        )


    policy = select_provider_policy(
        entry.provider,
        provider_policies,
    )

    result = download_verified_archive(
        entry.url,
        directory,
        entry.filename,
        expected_size=entry.size_bytes,
        expected_sha256=None,
        expected_md5=entry.original_md5,
        resolver=resolver,
        transport=transport,
        provider_policy=policy,
        control=control,
        on_progress=on_progress,
    )

    return OriginalToolchainDownloadResult(
        toolchain_id=entry.toolchain_id,
        provider=entry.provider,
        download=result,
        original_md5_verified=True,
        provider_sha256_verified=False,
        verification_method="original_md5",
    )



def probe_original_package(
    toolchain_id,
    *,
    resolver,
    max_bytes=8 * 1024**3,
):
    """Read original package metadata without downloading its body."""
    import http.client
    from urllib.parse import urlsplit

    from .download_catalog import select_original_download
    from app.services.download_engine.network import (
        validate_public_address,
    )
    from app.services.download_engine.https_transport import (
        PinnedHTTPSConnection,
    )

    if type(max_bytes) is not int or not 0 < max_bytes <= 8 * 1024**3:
        raise ToolchainDownloadError("Invalid download limit.")

    source = select_original_download(
        toolchain_id,
        size_bytes=1,
    )

    parsed = urlsplit(source.url)
    host = parsed.hostname

    addresses = tuple(
        validate_public_address(address)
        for address in resolver(host, 443)
    )

    if not addresses or len(addresses) > 64:
        raise ToolchainDownloadError(
            "Invalid resolved addresses."
        )

    # Use the existing pinned HTTPS transport.
    # Constructor compatibility is checked before integration.
    connection = PinnedHTTPSConnection(
        host,
        addresses[0],
        timeout=15,
    )

    try:
        path = parsed.path or "/"

        if parsed.query:
            path += "?" + parsed.query

        connection.request(
            "HEAD",
            path,
            headers={"Accept-Encoding": "identity"},
        )

        response = connection.getresponse()

        if response.status != 200:
            raise ToolchainDownloadError(
                f"Original package HTTP {response.status}."
            )

        lengths = response.headers.get_all(
            "Content-Length", []
        )

        if (
            len(lengths) != 1
            or not lengths[0].isascii()
            or not lengths[0].isdecimal()
            or len(lengths[0]) > 10
        ):
            raise ToolchainDownloadError(
                "Invalid original package size."
            )

        size = int(lengths[0])

        if not 0 < size <= max_bytes:
            raise ToolchainDownloadError(
                "Original package exceeds download limit."
            )

        return {
            "toolchain_id": toolchain_id,
            "size_bytes": size,
            "last_modified": response.getheader("Last-Modified"),
            "etag": response.getheader("ETag"),
        }

    finally:
        connection.close()
