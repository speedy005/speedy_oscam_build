"""Independent toolchain download catalog."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, unquote

from app.core.config import PROJECT_ROOT


CATALOG_PATH = (
    PROJECT_ROOT / "app" / "resources"
    / "toolchain_downloads.json"
)

ID_PATTERN = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}"
)

SHA256_PATTERN = re.compile(r"[a-fA-F0-9]{64}")

ARCHIVE_PATTERN = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,239}"
)

MAX_CATALOG_BYTES = 4 * 1024 * 1024

MAX_ARCHIVE_BYTES = 8 * 1024 * 1024 * 1024


class DownloadCatalogError(ValueError):
    pass


@dataclass(frozen=True)
class ToolchainDownload:
    toolchain_id: str
    version: str
    provider: str
    url: str
    filename: str
    sha256: str
    size_bytes: int


def validate_entry(entry):
    fields = {
        "toolchain_id", "version", "provider",
        "url", "filename", "sha256", "size_bytes",
    }

    if not isinstance(entry, dict) or set(entry) != fields:
        raise DownloadCatalogError("Invalid catalog entry")

    for key in fields - {"size_bytes"}:
        value = entry[key]

        if (
            not isinstance(value, str)
            or not value
            or len(value) > 4096
            or value != value.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
        ):
            raise DownloadCatalogError(
                f"Invalid field: {key}"
            )

    if not ID_PATTERN.fullmatch(entry["toolchain_id"]):
        raise DownloadCatalogError("Invalid toolchain ID")

    if not SHA256_PATTERN.fullmatch(entry["sha256"]):
        raise DownloadCatalogError("Invalid SHA256")

    filename = entry["filename"]

    if (
        not ARCHIVE_PATTERN.fullmatch(filename)
        or ".." in filename
        or not filename.endswith(
            (".tar.xz", ".tar.gz", ".tar.bz2", ".zip")
        )
    ):
        raise DownloadCatalogError("Invalid archive name")

    size = entry["size_bytes"]

    if type(size) is not int or not 0 < size <= MAX_ARCHIVE_BYTES:
        raise DownloadCatalogError("Invalid archive size")

    url = entry["url"]

    if any(c.isspace() for c in url) or chr(92) in url:
        raise DownloadCatalogError("Invalid URL")

    try:
        parsed = urlsplit(url)
        host = parsed.hostname

        if (
            parsed.scheme != "https"
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
            or parsed.fragment
        ):
            raise DownloadCatalogError("Unsafe download URL")

    except ValueError as exc:
        raise DownloadCatalogError(
            "Invalid download URL"
        ) from exc

    path = unquote(parsed.path)

    if (
        chr(92) in path
        or any(ord(c) < 32 for c in path)
        or any(p in (".", "..") for p in path.split("/"))
        or path.rsplit("/", 1)[-1] != filename
    ):
        raise DownloadCatalogError("Invalid archive URL path")

    return ToolchainDownload(
        **{
            **entry,
            "sha256": entry["sha256"].lower(),
        }
    )


def unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise DownloadCatalogError(
                f"Duplicate JSON key: {key}"
            )

        result[key] = value

    return result


def parse_download_catalog(text):
    if not isinstance(text, str):
        raise DownloadCatalogError("Expected JSON text")

    try:
        if len(text.encode("utf-8")) > MAX_CATALOG_BYTES:
            raise DownloadCatalogError("Catalog too large")

        data = json.loads(
            text,
            object_pairs_hook=unique_object,
        )

    except (ValueError, UnicodeError, RecursionError) as exc:
        raise DownloadCatalogError("Invalid catalog JSON") from exc

    if (
        not isinstance(data, dict)
        or set(data) != {"schema_version", "toolchains"}
        or type(data["schema_version"]) is not int
        or data["schema_version"] != 1
        or not isinstance(data["toolchains"], list)
    ):
        raise DownloadCatalogError("Invalid catalog schema")

    entries = {}

    for raw in data["toolchains"]:
        entry = validate_entry(raw)
        key = entry.toolchain_id.casefold()

        if key in entries:
            raise DownloadCatalogError(
                "Duplicate toolchain ID"
            )

        entries[key] = entry

    return tuple(entries.values())


def load_download_catalog(path=CATALOG_PATH):
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_CATALOG_BYTES + 1)

    if len(data) > MAX_CATALOG_BYTES:
        raise DownloadCatalogError("Catalog too large")

    try:
        text = data.decode("utf-8")
    except UnicodeError as exc:
        raise DownloadCatalogError("Invalid encoding") from exc

    return parse_download_catalog(text)


def find_download(toolchain_id, entries):
    return next(
        (
            entry for entry in entries
            if entry.toolchain_id == toolchain_id
        ),
        None,
    )


SOURCE_CATALOG_PATH = (
    PROJECT_ROOT / "app" / "resources"
    / "toolchain_sources.json"
)


def load_toolchain_sources(path=SOURCE_CATALOG_PATH):
    """Read independent source information without network access."""
    from .provider_config import PROVIDER_POLICIES

    providers = {
        policy.provider: policy
        for policy in PROVIDER_POLICIES
    }

    host_providers = {
        "simplebuild.dedyn.io": "simplebuild",
        "toolchains.bootlin.com": "bootlin",
        "files.streamboard.tv": "streamboard",
    }

    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_CATALOG_BYTES + 1)

    if len(raw) > MAX_CATALOG_BYTES:
        raise DownloadCatalogError("Source catalog too large")

    try:
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique_object,
        )
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise DownloadCatalogError(
            "Invalid source catalog"
        ) from exc

    if (
        not isinstance(data, dict)
        or type(data.get("schema_version")) is not int
        or data["schema_version"] != 1
        or data.get("catalog_type")
        != "independent_toolchain_sources"
        or data.get("production_authorized") is not False
        or data.get("errors") != []
        or not isinstance(data.get("toolchains"), list)
    ):
        raise DownloadCatalogError("Invalid source schema")

    entries = []
    seen = set()

    for item in data["toolchains"]:
        if not isinstance(item, dict):
            raise DownloadCatalogError("Invalid source entry")

        tid = item.get("toolchain_id")
        url = item.get("url")
        filename = item.get("filename")
        host = item.get("source_host")
        md5 = item.get("original_md5")

        if (
            not isinstance(tid, str)
            or not ID_PATTERN.fullmatch(tid)
            or ".." in tid
            or tid.casefold() in seen
            or not isinstance(url, str)
            or not isinstance(filename, str)
            or not ARCHIVE_PATTERN.fullmatch(filename)
            or ".." in filename
            or not filename.endswith((".tar.xz", ".tar.bz2"))
            or not isinstance(host, str)
            or host not in host_providers
            or not isinstance(md5, str)
            or not re.fullmatch(r"[a-f0-9]{32}", md5)
            or item.get("download_authorized") is not False
            or item.get("verification_pending") is not True
            or item.get("sha256") is not None
            or item.get("size_bytes") is not None
        ):
            raise DownloadCatalogError("Invalid source entry")

        parsed = urlsplit(url)

        if (
            parsed.hostname != host
            or parsed.path.rsplit("/", 1)[-1] != filename
            or "$" in url
        ):
            raise DownloadCatalogError("Invalid source URL")

        provider = host_providers[host]
        providers[provider].authorize(url, redirect=False)

        seen.add(tid.casefold())

        entries.append({
            "toolchain_id": tid,
            "provider": provider,
            "source_host": host,
            "url": url,
            "filename": filename,
            "original_md5": md5,
            "local_archive_evidence_available": isinstance(
                item.get("local_archive_evidence"), dict
            ),
            "verification_pending": True,
            "download_authorized": False,
        })

    return tuple(entries)



@dataclass(frozen=True)
class OriginalToolchainDownload:
    toolchain_id: str
    provider: str
    url: str
    filename: str
    original_md5: str
    size_bytes: int


def select_original_download(
    toolchain_id,
    *,
    size_bytes,
    sources=None,
):
    """Select a pinned original source with a bounded package size."""
    if (
        not isinstance(toolchain_id, str)
        or not ID_PATTERN.fullmatch(toolchain_id)
        or ".." in toolchain_id
        or toolchain_id.casefold() == "native"
    ):
        raise DownloadCatalogError("Invalid toolchain ID.")

    if (
        type(size_bytes) is not int
        or not 0 < size_bytes <= MAX_ARCHIVE_BYTES
    ):
        raise DownloadCatalogError("Invalid original archive size.")

    if sources is None:
        sources = load_toolchain_sources()

    matches = [
        item for item in sources
        if item["toolchain_id"] == toolchain_id
    ]

    if len(matches) != 1:
        raise DownloadCatalogError(
            "Original toolchain source unavailable."
        )

    source = matches[0]

    # Reuse the existing URL and archive validation.
    # This is only a structural validation, not a SHA256 reference.
    validated = validate_entry({
        "toolchain_id": toolchain_id,
        "version": "unknown",
        "provider": source["provider"],
        "url": source["url"],
        "filename": source["filename"],
        "sha256": "0" * 64,
        "size_bytes": size_bytes,
    })

    md5 = source["original_md5"]

    if (
        not isinstance(md5, str)
        or not re.fullmatch(r"[a-f0-9]{32}", md5)
    ):
        raise DownloadCatalogError("Invalid original MD5.")

    from .provider_config import PROVIDER_POLICIES
    from app.services.download_engine.providers import (
        select_provider_policy,
    )

    policy = select_provider_policy(
        validated.provider,
        PROVIDER_POLICIES,
    )

    policy.authorize(validated.url)

    return OriginalToolchainDownload(
        toolchain_id=validated.toolchain_id,
        provider=validated.provider,
        url=validated.url,
        filename=validated.filename,
        original_md5=md5,
        size_bytes=validated.size_bytes,
    )
