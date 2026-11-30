"""Read-only independent toolchain update planning."""

from dataclasses import dataclass
from enum import Enum

from .download_catalog import ToolchainDownload
from .installed_versions import (
    InstalledToolchain,
    InstallationStatus,
    inspect_installed_versions,
)
from .versions import VersionRelation, compare_provider_versions


class UpdateStatus(str, Enum):
    UPDATE_AVAILABLE = "update_available"
    UP_TO_DATE = "up_to_date"
    NEWER_INSTALLED = "newer_installed"
    INSTALL_AVAILABLE = "install_available"
    UNKNOWN_VERSION = "unknown_version"
    PACKAGE_CHANGED = "package_changed"
    PROVIDER_CHANGED = "provider_changed"
    INVALID_METADATA = "invalid_metadata"
    NO_DOWNLOAD = "no_download"
    UNSAFE_PATH = "unsafe_path"


@dataclass(frozen=True)
class UpdatePlan:
    toolchain_id: str
    status: UpdateStatus
    installed_version: str | None = None
    available_version: str | None = None
    provider: str | None = None
    download_bytes: int = 0
    installed_sha256: str | None = None
    available_sha256: str | None = None

    @property
    def actionable(self):
        return self.status in {
            UpdateStatus.UPDATE_AVAILABLE,
            UpdateStatus.INSTALL_AVAILABLE,
        }

    def to_dict(self):
        return {
            "toolchain_id": self.toolchain_id,
            "status": self.status.value,
            "installed_version": self.installed_version,
            "available_version": self.available_version,
            "provider": self.provider,
            "download_bytes": self.download_bytes,
            "installed_sha256": self.installed_sha256,
            "available_sha256": self.available_sha256,
            "actionable": self.actionable,
        }


def plan_update(installed, available=None):
    if not isinstance(installed, InstalledToolchain):
        raise ValueError("Invalid installation record.")

    if available is not None:
        if not isinstance(available, ToolchainDownload):
            raise ValueError("Invalid download record.")

        if available.toolchain_id != installed.toolchain_id:
            raise ValueError("Toolchain ID mismatch.")

    metadata = installed.metadata

    def result(status):
        return UpdatePlan(
            toolchain_id=installed.toolchain_id,
            status=status,
            installed_version=installed.version,
            available_version=(
                available.version if available else None
            ),
            provider=(
                available.provider if available else None
            ),
            download_bytes=(
                available.size_bytes if available else 0
            ),
            installed_sha256=(
                metadata.sha256 if metadata else None
            ),
            available_sha256=(
                available.sha256 if available else None
            ),
        )

    if installed.status == InstallationStatus.UNSAFE_PATH:
        return result(UpdateStatus.UNSAFE_PATH)

    if installed.status == InstallationStatus.INVALID_METADATA:
        return result(UpdateStatus.INVALID_METADATA)

    if available is None:
        return result(UpdateStatus.NO_DOWNLOAD)

    if installed.status == InstallationStatus.NOT_INSTALLED:
        return result(UpdateStatus.INSTALL_AVAILABLE)

    if (
        installed.status == InstallationStatus.UNKNOWN_VERSION
        or metadata is None
    ):
        return result(UpdateStatus.UNKNOWN_VERSION)

    if metadata.provider != available.provider:
        return result(UpdateStatus.PROVIDER_CHANGED)

    relation = compare_provider_versions(
        metadata.version,
        available.version,
        available.provider,
    )

    if relation == VersionRelation.UNKNOWN:
        return result(UpdateStatus.UNKNOWN_VERSION)

    if relation == VersionRelation.NEWER:
        return result(UpdateStatus.NEWER_INSTALLED)

    if relation == VersionRelation.OLDER:
        return result(UpdateStatus.UPDATE_AVAILABLE)

    if (
        metadata.sha256.lower() != available.sha256.lower()
        or metadata.size_bytes != available.size_bytes
        or metadata.filename != available.filename
    ):
        return result(UpdateStatus.PACKAGE_CHANGED)

    return result(UpdateStatus.UP_TO_DATE)


def plan_updates(root, toolchain_ids, catalog):
    downloads = {}

    for entry in catalog:
        if not isinstance(entry, ToolchainDownload):
            raise ValueError("Invalid download record.")

        key = entry.toolchain_id.casefold()

        if key in downloads:
            raise ValueError("Duplicate download record.")

        downloads[key] = entry

    installed = inspect_installed_versions(
        root, toolchain_ids
    )

    return tuple(
        plan_update(
            item,
            downloads.get(item.toolchain_id.casefold()),
        )
        for item in installed
    )


def summarize_updates(plans):
    plans = tuple(plans)

    counts = {
        status.value: 0
        for status in UpdateStatus
    }

    for plan in plans:
        counts[plan.status.value] += 1

    return {
        "total": len(plans),
        "counts": counts,
        "actionable": sum(
            plan.actionable for plan in plans
        ),
        "download_bytes": sum(
            plan.download_bytes
            for plan in plans
            if plan.actionable
        ),
        "items": [
            plan.to_dict() for plan in plans
        ],
    }


def _summarize_sha256_download_availability():
    """Combine source information and verified package availability."""
    from .download_catalog import (
        load_toolchain_sources,
        load_download_catalog,
    )
    from .verified_downloader import select_download

    sources = load_toolchain_sources()
    downloads = load_download_catalog()

    verified = {
        entry.toolchain_id: entry
        for entry in downloads
    }

    items = []

    for source in sources:
        tid = source["toolchain_id"]
        entry = verified.get(tid)

        available = (
            entry is not None
            and entry.provider == source["provider"]
            and entry.url == source["url"]
            and entry.filename == source["filename"]
        )

        if available:
            select_download(tid, downloads)

        items.append({
            "toolchain_id": tid,
            "provider": source["provider"],
            "source_available": True,
            "local_archive_evidence_available": (
                source["local_archive_evidence_available"]
            ),
            "verified_catalog_entry_available": available,
            "verification_pending": not available,
            "available_version": (
                entry.version if available else None
            ),
            "download_bytes": (
                entry.size_bytes if available else None
            ),
            "status": (
                "verified_catalog_entry"
                if available
                else "verification_pending"
            ),
        })

    ready = sum(
        item["verified_catalog_entry_available"]
        for item in items
    )

    return {
        "total": len(items),
        "verified_catalog_entries": ready,
        "verification_pending": len(items) - ready,
        "local_archive_evidence": sum(
            item["local_archive_evidence_available"]
            for item in items
        ),
        "items": items,
    }


def compare_original_package(
    installed,
    source,
    remote,
):
    """Compare original package identity and HTTP metadata.

    HTTP timestamps and ETags indicate possible changes.
    They do not authenticate new archive contents.
    """
    from email.utils import parsedate_to_datetime

    from .installation_metadata import (
        validate_original_metadata,
    )

    from .download_catalog import (
        select_original_download,
    )

    installed = validate_original_metadata(installed)

    tid = installed["toolchain_id"]

    if (
        not isinstance(source, dict)
        or not isinstance(remote, dict)
        or source.get("toolchain_id") != tid
        or remote.get("toolchain_id") != tid
    ):
        raise ValueError("Original package identity mismatch.")

    entry = select_original_download(
        tid,
        size_bytes=remote.get("size_bytes"),
        sources=(source,),
    )

    def timestamp(value):
        if value is None:
            return None

        if (
            not isinstance(value, str)
            or not value
            or len(value) > 1024
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
        ):
            raise ValueError("Invalid server timestamp.")

        result = parsedate_to_datetime(value)

        if result.tzinfo is None:
            raise ValueError("Missing server timezone.")

        return result

    old_time = timestamp(installed["last_modified"])
    new_time = timestamp(remote.get("last_modified"))

    old_etag = installed["etag"]
    new_etag = remote.get("etag")

    if new_etag is not None and (
        not isinstance(new_etag, str)
        or not new_etag
        or len(new_etag) > 1024
        or any(ord(c) < 32 or ord(c) == 127 for c in new_etag)
    ):
        raise ValueError("Invalid server ETag.")

    checksum_changed = (
        installed["original_md5"] != entry.original_md5
    )

    source_changed = (
        installed["url"] != entry.url
    )

    size_changed = (
        installed["size_bytes"] != entry.size_bytes
    )

    timestamp_changed = (
        old_time is not None
        and new_time is not None
        and old_time != new_time
    )

    timestamp_newer = (
        old_time is not None
        and new_time is not None
        and new_time > old_time
    )

    etag_changed = (
        old_etag is not None
        and new_etag is not None
        and old_etag != new_etag
    )

    comparable = (
        (old_time is not None and new_time is not None)
        or (old_etag is not None and new_etag is not None)
    )

    if checksum_changed:
        status = "original_update_available"

    elif (
        source_changed
        or size_changed
        or timestamp_changed
        or etag_changed
    ):
        status = "original_metadata_changed"

    elif comparable:
        status = "original_unchanged"

    else:
        status = "original_metadata_unknown"

    return {
        "toolchain_id": tid,
        "status": status,
        "actionable": checksum_changed,
        "verification_method": "original_md5",
        "provider_sha256_verified": False,
        "checksum_changed": checksum_changed,
        "source_changed": source_changed,
        "size_changed": size_changed,
        "timestamp_changed": timestamp_changed,
        "timestamp_newer": timestamp_newer,
        "etag_changed": etag_changed,
        "installed_last_modified": installed["last_modified"],
        "available_last_modified": remote.get("last_modified"),
        "installed_md5": installed["original_md5"],
        "available_md5": entry.original_md5,
        "download_bytes": entry.size_bytes,
        "backup_required": checksum_changed,
        "confirmation_required": checksum_changed,
    }


def plan_library_update(
    family,
    installed_version,
    available_version,
    *,
    compatibility_verified=False,
    system_library=False,
):
    """Plan a library update without performing any operation."""

    from .versions import compare_library_versions

    if not isinstance(family, str) or not family:
        raise ValueError("Invalid library family.")

    if type(compatibility_verified) is not bool:
        raise ValueError("Invalid compatibility flag.")

    if type(system_library) is not bool:
        raise ValueError("Invalid system library flag.")

    relation = compare_library_versions(
        installed_version,
        available_version,
        family,
    )

    if system_library:
        status = "system_library_protected"
    elif relation.value == "unknown":
        status = "version_unknown"
    elif relation.value == "equal":
        status = "up_to_date"
    elif not compatibility_verified:
        status = "compatibility_pending"
    elif relation.value == "older":
        status = "update_available"
    elif relation.value == "newer":
        status = "downgrade_available"
    else:
        raise ValueError("Unexpected version relation.")

    change_available = status in (
        "update_available",
        "downgrade_available",
    )

    return {
        "library_id": family,
        "installed_version": installed_version,
        "available_version": available_version,
        "version_relation": relation.value,
        "status": status,
        "system_library": system_library,
        "compatibility_verified": compatibility_verified,
        "change_available": change_available,
        "backup_required": change_available,
        "confirmation_required": change_available,
        "downgrade_confirmation_required": (
            status == "downgrade_available"
        ),
        "actionable": False,
        "planning_only": True,
        "download_authorized": False,
        "execution_authorized": False,
    }


def summarize_download_availability():
    """Describe independent SHA256 and original MD5 sources."""

    from .download_catalog import (
        load_download_catalog,
        load_toolchain_sources,
    )

    result = _summarize_sha256_download_availability()

    sources = {
        entry["toolchain_id"]: entry
        for entry in load_toolchain_sources()
    }

    sha256_ids = {
        entry.toolchain_id.casefold()
        for entry in load_download_catalog()
    }

    original_count = 0
    available_count = 0

    for item in result["items"]:
        toolchain_id = item["toolchain_id"]

        source = sources.get(toolchain_id)

        sha256_available = (
            item["verified_catalog_entry_available"] is True
        )

        original_available = (
            not sha256_available
            and toolchain_id.casefold() != "native"
            and toolchain_id.casefold() not in sha256_ids
            and source is not None
            and bool(source.get("original_md5"))
        )

        item["original_source_available"] = original_available

        item["download_candidate_available"] = (
            sha256_available or original_available
        )

        item["provider_sha256_available"] = sha256_available

        item["remote_availability_verified"] = False

        item["confirmation_required"] = True

        if sha256_available:
            item["verification_method"] = "provider_sha256"
        elif original_available:
            item["verification_method"] = "original_md5"
            original_count += 1
        else:
            item["verification_method"] = None

        if item["download_candidate_available"]:
            available_count += 1

    result["original_source_candidates"] = original_count
    result["download_candidates"] = available_count

    return result
