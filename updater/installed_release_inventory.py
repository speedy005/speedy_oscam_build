"""Read-only inspection of unexpected installed release entries."""

from dataclasses import dataclass
import os
import re
import stat

from installer.release_archive import MAX_MEMBERS

from updater.installed_release_integrity import (
    _validate_root,
    inspect_installed_release,
)

from updater.release_manifest_binding import (
    bind_release_manifest,
)


SEPARATE_ROOTS = frozenset({
    ".venv",
    "backups",
})

CACHE_NAME = re.compile(
    r"[A-Za-z0-9_]+\.cpython-[0-9]+"
    r"(?:\.opt-[12])?\.pyc"
)


class InstalledReleaseInventoryError(ValueError):
    """Unsafe installed release inventory."""


@dataclass(frozen=True)
class InstalledReleaseInventory:
    program_root: object
    status: str
    reason: str
    unexpected_files: tuple[str, ...] = ()
    unexpected_directories: tuple[str, ...] = ()
    unsafe_entries: tuple[str, ...] = ()
    missing_files: tuple[str, ...] = ()
    excluded_roots: tuple[str, ...] = ()
    cache_files: tuple[str, ...] = ()
    inspected_entries: int = 0
    protected_marker_identity: tuple | None = None
    expected_files_verified: bool = False
    installed_version_verified: bool = False
    program_inventory_verified: bool = False
    complete_inventory_verified: bool = False
    environment_verified: bool = False
    cache_contents_verified: bool = False
    release_authentication_verified: bool = False
    network_performed: bool = False
    download_performed: bool = False
    update_authorized: bool = False
    update_performed: bool = False
    production_authorized: bool = False


def _scan_inventory(root, manifest):
    expected = {
        item.path for item in manifest.files
    }

    directories = set()

    for path in expected:
        parts = path.split("/")

        for depth in range(1, len(parts)):
            directories.add(
                "/".join(parts[:depth])
            )

    observed = set()
    unexpected_files = []
    unexpected_directories = []
    unsafe_entries = []
    excluded_roots = []
    cache_files = []
    inspected_entries = 0

    from app.core.installation_layout import (
        PRODUCTION_INSTALLATION_MARKER,
        _inspect_production_marker_at_program,
    )

    protected_identity = None

    pending = [(root, "", False)]

    while pending:
        directory, prefix, cache = pending.pop()

        before = directory.lstat()

        if (
            not stat.S_ISDIR(before.st_mode)
            or directory.resolve() != directory
        ):
            raise InstalledReleaseInventoryError(
                "Unsafe inventory directory."
            )

        with os.scandir(directory) as entries:
            for entry in entries:
                inspected_entries += 1

                if inspected_entries > MAX_MEMBERS:
                    raise InstalledReleaseInventoryError(
                        "Installed inventory limit exceeded."
                    )

                relative = (
                    prefix + "/" + entry.name
                    if prefix
                    else entry.name
                )

                info = entry.stat(
                    follow_symlinks=False
                )

                is_directory = stat.S_ISDIR(
                    info.st_mode
                )

                is_file = stat.S_ISREG(
                    info.st_mode
                )

                if not is_directory and (
                    not is_file or info.st_nlink != 1
                ):
                    unsafe_entries.append(relative)
                    continue

                if (
                    not prefix
                    and entry.name.casefold()
                    == PRODUCTION_INSTALLATION_MARKER.casefold()
                ):
                    if entry.name != PRODUCTION_INSTALLATION_MARKER:
                        unsafe_entries.append(relative)
                        continue

                    try:
                        protected_identity = (
                            _inspect_production_marker_at_program(root)
                        )
                    except (OSError, ValueError):
                        unsafe_entries.append(relative)

                    continue

                if not prefix and entry.name in (
                    SEPARATE_ROOTS
                ):
                    if is_directory:
                        excluded_roots.append(relative)
                    else:
                        unsafe_entries.append(relative)

                    continue

                if cache:
                    if (
                        is_file
                        and CACHE_NAME.fullmatch(
                            entry.name
                        )
                    ):
                        source_name = (
                            entry.name.split(
                                ".cpython-", 1
                            )[0] + ".py"
                        )

                        parent = prefix.rsplit(
                            "/", 1
                        )[0] if "/" in prefix else ""

                        source = (
                            parent + "/" + source_name
                            if parent
                            else source_name
                        )

                        if source in expected:
                            cache_files.append(relative)
                        else:
                            unexpected_files.append(
                                relative
                            )

                    elif is_directory:
                        unexpected_directories.append(
                            relative
                        )

                    else:
                        unexpected_files.append(
                            relative
                        )

                    continue

                if relative in expected:
                    if is_file:
                        observed.add(relative)
                    else:
                        unsafe_entries.append(relative)

                    continue

                if relative in directories:
                    if is_directory:
                        pending.append(
                            (
                                directory / entry.name,
                                relative,
                                False,
                            )
                        )
                    else:
                        unsafe_entries.append(relative)

                    continue

                if (
                    is_directory
                    and entry.name == "__pycache__"
                    and (
                        prefix in directories
                        or not prefix
                    )
                ):
                    pending.append(
                        (
                            directory / entry.name,
                            relative,
                            True,
                        )
                    )

                elif is_directory:
                    unexpected_directories.append(
                        relative
                    )

                else:
                    unexpected_files.append(relative)

        after = directory.lstat()

        def identity(info):
            return (
                info.st_dev,
                info.st_ino,
                info.st_mode,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        if identity(before) != identity(after):
            raise InstalledReleaseInventoryError(
                "Inventory changed during inspection."
            )

    if protected_identity is not None:
        if (
            _inspect_production_marker_at_program(root)
            != protected_identity
        ):
            raise InstalledReleaseInventoryError(
                "Protected installation marker changed."
            )

    return {
        "protected_marker_identity": protected_identity,
        "unexpected_files": tuple(
            sorted(unexpected_files)
        ),
        "unexpected_directories": tuple(
            sorted(unexpected_directories)
        ),
        "unsafe_entries": tuple(
            sorted(unsafe_entries)
        ),
        "missing_files": tuple(
            sorted(expected - observed)
        ),
        "excluded_roots": tuple(
            sorted(excluded_roots)
        ),
        "cache_files": tuple(
            sorted(cache_files)
        ),
        "inspected_entries": inspected_entries,
    }


def inspect_installed_inventory(
    program_root,
    identity,
    manifest_document,
):
    """Inspect program inventory without deleting any entries."""

    bound = bind_release_manifest(
        identity,
        manifest_document,
    )

    root_identity = _validate_root(program_root)

    def result(status, reason, **kwargs):
        return InstalledReleaseInventory(
            program_root=program_root,
            status=status,
            reason=reason,
            **kwargs,
        )

    try:
        first = _scan_inventory(
            program_root,
            bound.manifest,
        )

    except (OSError, ValueError):
        return result(
            "blocked",
            "inventory_inspection_failed",
        )

    if first["unsafe_entries"]:
        return result(
            "blocked",
            "unsafe_program_entries",
            **first,
        )

    if (
        first["unexpected_files"]
        or first["unexpected_directories"]
    ):
        return result(
            "blocked",
            "unexpected_program_entries",
            **first,
        )

    if first["missing_files"]:
        return result(
            "repair_required",
            "missing_release_files",
            **first,
        )

    integrity = inspect_installed_release(
        program_root,
        identity,
        manifest_document,
    )

    if (
        integrity.status != "verification_required"
        or integrity.expected_files_verified is not True
        or integrity.installed_version_verified is not True
        or integrity.update_authorized is not False
        or integrity.production_authorized is not False
    ):
        return result(
            "blocked",
            "release_integrity_not_verified",
            **first,
        )

    try:
        second = _scan_inventory(
            program_root,
            bound.manifest,
        )

        if (
            first != second
            or _validate_root(program_root)
            != root_identity
        ):
            return result(
                "blocked",
                "program_inventory_changed",
                **second,
            )

    except (
        OSError,
        ValueError,
    ):
        return result(
            "blocked",
            "inventory_reinspection_failed",
        )

    if second["cache_files"]:
        return result(
            "verification_required",
            "python_cache_verification_required",
            expected_files_verified=True,
            installed_version_verified=True,
            **second,
        )

    return result(
        "verification_required",
        "program_inventory_verified",
        expected_files_verified=True,
        installed_version_verified=True,
        program_inventory_verified=True,
        **second,
    )
