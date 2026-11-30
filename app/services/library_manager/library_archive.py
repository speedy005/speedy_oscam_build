"""Create library ZIP archives from verified ELF snapshots."""

from dataclasses import dataclass, asdict
from pathlib import Path
import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile

from .snapshot_resolver import SnapshotResolution


class LibraryArchiveError(ValueError):
    """Invalid or unsafe library archive request."""


@dataclass(frozen=True)
class LibraryArchiveResult:
    filename: str
    size_bytes: int
    sha256: str
    library_count: int
    included_bytes: int

    def to_dict(self):
        return asdict(self)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def validate_name(name):
    if (
        not isinstance(name, str)
        or not re.fullmatch(
            r"[A-Za-z0-9_+.-]{1,255}", name
        )
        or name in (".", "..")
    ):
        raise LibraryArchiveError(
            "Unsafe archive filename."
        )

    return name


def zip_entry(name, mode=0o644):
    entry = zipfile.ZipInfo(
        name,
        date_time=(1980, 1, 1, 0, 0, 0),
    )

    entry.create_system = 3
    entry.compress_type = zipfile.ZIP_DEFLATED

    entry.external_attr = (
        (stat.S_IFREG | mode) << 16
    )

    return entry


def create_library_archive(
    resolution,
    destination,
    *,
    approved_libraries=(),
    policy_report=None,
    version_report=None,
    max_total_bytes=512 * 1024**2,
):
    """Package explicitly approved runtime libraries."""

    if not isinstance(
        resolution, SnapshotResolution
    ):
        raise LibraryArchiveError(
            "Invalid dependency resolution."
        )

    if (
        type(max_total_bytes) is not int
        or max_total_bytes <= 0
    ):
        raise LibraryArchiveError(
            "Invalid archive size limit."
        )

    if not isinstance(
        approved_libraries, (tuple, list)
    ):
        raise LibraryArchiveError(
            "Invalid library approval list."
        )

    approved = set()

    for name in approved_libraries:
        approved.add(validate_name(name))

    destination = Path(destination).absolute()

    validate_name(destination.name)

    if destination.suffix != ".zip":
        raise LibraryArchiveError(
            "Expected ZIP destination."
        )

    for component in (
        *reversed(destination.parent.parents),
        destination.parent,
    ):
        if component.is_symlink():
            raise LibraryArchiveError(
                "Unsafe destination directory."
            )

    if not destination.parent.is_dir():
        raise LibraryArchiveError(
            "Missing destination directory."
        )

    if os.path.lexists(destination):
        raise FileExistsError(destination)

    policy_entries = {}

    if policy_report is not None:
        from .library_policy import (
            LibraryPolicyReport,
        )

        if not isinstance(
            policy_report, LibraryPolicyReport
        ):
            raise LibraryArchiveError(
                "Invalid library policy report."
            )

        if set(policy_report.approved_libraries) != approved:
            raise LibraryArchiveError(
                "Policy approval mismatch."
            )

        for item in policy_report.entries:
            if item.name in policy_entries:
                raise LibraryArchiveError(
                    "Duplicate policy entry."
                )

            policy_entries[item.name] = item

        if set(policy_entries) != {
            item.name for item in resolution.libraries
        }:
            raise LibraryArchiveError(
                "Policy dependency mismatch."
            )

    versions = {}

    if version_report is not None:
        from .version_discovery import (
            VersionDiscoveryReport,
        )
        from .version_resolution import (
            resolve_library_versions,
        )

        if not isinstance(
            version_report, VersionDiscoveryReport
        ):
            raise LibraryArchiveError(
                "Invalid version discovery report."
            )

        versions = {
            item.name: item.to_dict()
            for item in resolve_library_versions(
                resolution,
                version_report.evidence,
            )
        }

    entries = {}
    names = set()
    included_bytes = 0
    manifest_entries = []

    for dependency in resolution.libraries:
        name = validate_name(dependency.name)

        if name.casefold() in names:
            raise LibraryArchiveError(
                "Duplicate library name."
            )

        names.add(name.casefold())

        snapshot = dependency.snapshot
        file = snapshot.file

        if not snapshot.compatible:
            raise LibraryArchiveError(
                "Unverified library ABI."
            )

        if (
            snapshot.dynamic.soname is not None
            and snapshot.dynamic.soname != name
        ):
            raise LibraryArchiveError(
                "Library SONAME mismatch."
            )

        if (
            len(file.data) != file.size_bytes
            or sha256_bytes(file.data) != file.sha256
        ):
            raise LibraryArchiveError(
                "Library snapshot integrity mismatch."
            )

        if file.mode & 0o6000:
            raise LibraryArchiveError(
                "Privileged library mode."
            )

        policy_entry = policy_entries.get(name)

        if policy_entry is not None:
            if policy_entry.sha256 != file.sha256:
                raise LibraryArchiveError(
                    "Policy SHA256 mismatch."
                )

        included = name in approved
        archive_path = None

        if included:
            archive_path = "libraries/" + name

            included_bytes += file.size_bytes

            if included_bytes > max_total_bytes:
                raise LibraryArchiveError(
                    "Archive byte limit exceeded."
                )

            entries[archive_path] = file.data

        manifest_entries.append({
            "name": name,
            "required_by": dependency.required_by,
            "source_path": file.requested_path,
            "real_path": file.real_path,
            "size_bytes": file.size_bytes,
            "sha256": file.sha256,
            "soname": snapshot.dynamic.soname,
            "included": included,
            "version_info": versions.get(name),
            "policy": (
                policy_entry.to_dict()
                if policy_entry is not None
                else None
            ),
            "archive_path": archive_path,
            "status": (
                "included"
                if included
                else "not_approved"
            ),
        })

    available = {
        item["name"]
        for item in manifest_entries
    }

    if approved - available:
        raise LibraryArchiveError(
            "Approval references unknown libraries."
        )

    manifest = {
        "schema_version": 1,
        "versions_documented": (
            version_report is not None
        ),
        "version_discovery": (
            version_report.to_dict()
            if version_report is not None
            else None
        ),
        "policy_documented": policy_report is not None,
        "binary": resolution.binary.to_dict(),
        "interpreter": (
            resolution.interpreter.to_dict()
            if resolution.interpreter is not None
            else None
        ),
        "interpreter_included": False,
        "libraries": sorted(
            manifest_entries,
            key=lambda item: item["name"],
        ),
        "included_count": len(entries),
        "included_bytes": included_bytes,
        "all_dependencies_included": (
            len(entries) == len(manifest_entries)
            and resolution.interpreter is None
        ),
    }

    library_count = len(entries)

    entries["manifest.json"] = (
        json.dumps(
            manifest,
            indent=2,
            sort_keys=True,
            ensure_ascii=True,
        ) + chr(10)
    ).encode("utf-8")

    entries["SHA256SUMS"] = "".join(
        sha256_bytes(data)
        + "  "
        + name
        + chr(10)
        for name, data in sorted(entries.items())
    ).encode("utf-8")

    fd, temporary_name = tempfile.mkstemp(
        prefix=".library-archive-",
        suffix=".tmp",
        dir=destination.parent,
    )

    temporary = Path(temporary_name)

    try:
        with os.fdopen(fd, "w+b") as handle:
            with zipfile.ZipFile(
                handle,
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=6,
            ) as archive:

                for name, data in sorted(
                    entries.items()
                ):
                    archive.writestr(
                        zip_entry(name),
                        data,
                    )

            handle.flush()
            os.fsync(handle.fileno())

            handle.seek(0)

            with zipfile.ZipFile(
                handle, mode="r"
            ) as archive:

                if archive.testzip() is not None:
                    raise LibraryArchiveError(
                        "ZIP integrity verification failed."
                    )

                if archive.namelist() != sorted(entries):
                    raise LibraryArchiveError(
                        "ZIP entry verification failed."
                    )

                for name, expected in entries.items():
                    if archive.read(name) != expected:
                        raise LibraryArchiveError(
                            "ZIP content verification failed."
                        )

            handle.seek(0)

            digest = hashlib.sha256()

            while True:
                chunk = handle.read(1024 * 1024)

                if not chunk:
                    break

                digest.update(chunk)

            size = os.fstat(
                handle.fileno()
            ).st_size

        os.link(temporary, destination)

        return LibraryArchiveResult(
            filename=destination.name,
            size_bytes=size,
            sha256=digest.hexdigest(),
            library_count=library_count,
            included_bytes=included_bytes,
        )

    finally:
        temporary.unlink(missing_ok=True)
