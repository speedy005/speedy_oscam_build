"""Read-only comparison of validated release manifests."""

from dataclasses import dataclass

from installer.release_manifest import (
    FileRecord,
    validate_manifest,
    parse_manifest,
)

from updater.version_comparison import (
    compare_release_versions,
)


@dataclass(frozen=True)
class ModifiedReleaseFile:
    path: str
    previous: FileRecord
    available: FileRecord
    size_changed: bool
    checksum_changed: bool


@dataclass(frozen=True)
class ManifestComparison:
    installed_version: str
    available_version: str
    version_status: str
    added: tuple[FileRecord, ...]
    modified: tuple[ModifiedReleaseFile, ...]
    removed: tuple[FileRecord, ...]
    unchanged: tuple[FileRecord, ...]
    installed_bytes: int
    available_bytes: int
    added_bytes: int
    removed_bytes: int
    modified_previous_bytes: int
    modified_available_bytes: int
    manifests_validated: bool = True
    installed_files_verified: bool = False
    release_authentication_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False

    @property
    def added_count(self):
        return len(self.added)

    @property
    def modified_count(self):
        return len(self.modified)

    @property
    def removed_count(self):
        return len(self.removed)

    @property
    def unchanged_count(self):
        return len(self.unchanged)

    @property
    def changed_count(self):
        return (
            self.added_count
            + self.modified_count
            + self.removed_count
        )

    @property
    def size_delta(self):
        return (
            self.available_bytes
            - self.installed_bytes
        )

    @property
    def changed_payload_bytes(self):
        return (
            self.added_bytes
            + self.modified_available_bytes
        )


def compare_release_manifests(
    installed,
    available,
    *,
    channel="stable",
):
    """Compare inventories without reading or changing files."""

    validate_manifest(installed)
    validate_manifest(available)

    version = compare_release_versions(
        installed.version,
        available.version,
        channel=channel,
    )

    previous = {
        item.path: item
        for item in installed.files
    }

    incoming = {
        item.path: item
        for item in available.files
    }

    previous_paths = set(previous)
    incoming_paths = set(incoming)

    added = tuple(
        incoming[path]
        for path in sorted(
            incoming_paths - previous_paths
        )
    )

    removed = tuple(
        previous[path]
        for path in sorted(
            previous_paths - incoming_paths
        )
    )

    modified = []
    unchanged = []

    for path in sorted(
        previous_paths & incoming_paths
    ):
        old = previous[path]
        new = incoming[path]

        size_changed = old.size != new.size
        checksum_changed = old.sha256 != new.sha256

        if size_changed or checksum_changed:
            modified.append(
                ModifiedReleaseFile(
                    path=path,
                    previous=old,
                    available=new,
                    size_changed=size_changed,
                    checksum_changed=checksum_changed,
                )
            )

        else:
            unchanged.append(new)

    return ManifestComparison(
        installed_version=installed.version,
        available_version=available.version,
        version_status=version.status,
        added=added,
        modified=tuple(modified),
        removed=removed,
        unchanged=tuple(unchanged),
        installed_bytes=sum(
            item.size for item in installed.files
        ),
        available_bytes=sum(
            item.size for item in available.files
        ),
        added_bytes=sum(
            item.size for item in added
        ),
        removed_bytes=sum(
            item.size for item in removed
        ),
        modified_previous_bytes=sum(
            item.previous.size
            for item in modified
        ),
        modified_available_bytes=sum(
            item.available.size
            for item in modified
        ),
    )


def compare_manifest_documents(
    installed_document,
    available_document,
    *,
    channel="stable",
):
    """Parse and compare existing release manifest documents."""

    return compare_release_manifests(
        parse_manifest(installed_document),
        parse_manifest(available_document),
        channel=channel,
    )
