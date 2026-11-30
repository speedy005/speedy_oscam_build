"""Read-only inventory for standalone application backups."""

from dataclasses import dataclass
from pathlib import Path
import os
import stat


MAX_BACKUP_ENTRIES = 500_000
MAX_BACKUP_DEPTH = 128

PROGRAM_EXCLUSIONS = frozenset({
    ".venv",
    ".git",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
})

CACHE_DIRECTORIES = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
})

RUNTIME_CONTROL_FILES = frozenset({
    ".speedy-update-pending",
    ".speedy-update-release-pending",
    ".speedy-update-startup-receipt",
    ".speedy-update-terminal-authorization",
    ".speedy-update-transaction-anchor",
    ".speedy-build-station.lock",
    ".speedy-runtime-state",
    ".speedy-restore-journal.json",
    '.speedy-restore-release-pending',
})


class BackupInventoryError(ValueError):
    """Backup inventory cannot safely be prepared."""


@dataclass(frozen=True)
class BackupEntry:
    scope: str
    relative_path: str
    kind: str
    size: int
    mode: int
    device: int
    inode: int
    modified_ns: int
    changed_ns: int
    link_target: str | None = None


@dataclass(frozen=True)
class BackupInventory:
    program_root: Path
    runtime_root: Path
    entries: tuple[BackupEntry, ...]
    excluded: tuple[str, ...]
    total_bytes: int
    file_count: int
    directory_count: int
    symlink_count: int
    inventory_only: bool = True
    content_hashes_verified: bool = False
    runtime_lock_verified: bool = False
    backup_created: bool = False
    restore_authorized: bool = False
    network_authorized: bool = False


def _validate_root(root):
    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root == Path("/")
        or ".." in root.parts
        or root.resolve() != root
    ):
        raise BackupInventoryError(
            "Invalid backup root."
        )

    if not stat.S_ISDIR(root.lstat().st_mode):
        raise BackupInventoryError(
            "Backup root must be a directory."
        )


def _validate_roots(program_root, runtime_root):
    _validate_root(program_root)
    _validate_root(runtime_root)

    if (
        program_root == runtime_root
        or program_root in runtime_root.parents
        or runtime_root in program_root.parents
    ):
        raise BackupInventoryError(
            "Backup roots overlap."
        )


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_nlink,
    )


def _validate_name(name):
    if (
        not name
        or name in {".", ".."}
        or "\\" in name
        or any(
            ord(character) < 32
            or ord(character) == 127
            for character in name
        )
    ):
        raise BackupInventoryError(
            "Unsafe backup entry name."
        )

    try:
        name.encode("utf-8")

    except UnicodeError as exc:
        raise BackupInventoryError(
            "Invalid backup entry encoding."
        ) from exc


def _excluded(scope, parts, is_directory):
    name = parts[-1]

    if (
        is_directory
        and name in CACHE_DIRECTORIES
    ):
        return True

    if name.endswith((".pyc", ".pyo")):
        return True

    if scope == "program":
        if parts[0] in PROGRAM_EXCLUSIONS:
            return True

        if (
            len(parts) == 1
            and name.startswith("OSCam_")
            and name.endswith("_Tests.txt")
        ):
            return True

    if scope == "runtime":
        if (
            len(parts) == 1
            and name in RUNTIME_CONTROL_FILES
        ):
            return True

    # Do not exclude the general backups directory.
    # It may contain valuable configuration backups.
    #
    # Reserve a dedicated directory for complete
    # standalone backup archives.

    if parts[0] == "full-backup-archives":
        return True

    return False


def _validate_symlink(scope_root, path, target):
    if (
        not target
        or any(
            ord(character) < 32
            or ord(character) == 127
            for character in target
        )
    ):
        raise BackupInventoryError(
            "Invalid symbolic link."
        )

    target_path = Path(target)

    if target_path.is_absolute():
        raise BackupInventoryError(
            "Absolute symbolic link requires review."
        )

    resolved = (path.parent / target_path).resolve()

    if (
        resolved != scope_root
        and scope_root not in resolved.parents
    ):
        raise BackupInventoryError(
            "Symbolic link escapes backup root."
        )


def _scan_scope(scope, root, entries, excluded):
    root_before = root.lstat()

    def walk(directory, parent_parts):
        if len(parent_parts) >= MAX_BACKUP_DEPTH:
            raise BackupInventoryError(
                "Backup directory depth exceeded."
            )

        before = directory.lstat()

        if not stat.S_ISDIR(before.st_mode):
            raise BackupInventoryError(
                "Backup directory changed."
            )

        with os.scandir(directory) as iterator:
            children = []

            for child in iterator:
                if (
                    len(entries)
                    + len(excluded)
                    + len(children)
                    >= MAX_BACKUP_ENTRIES
                ):
                    raise BackupInventoryError(
                        "Backup entry limit exceeded."
                    )

                children.append(child)

        children.sort(key=lambda item: item.name)

        for child in children:
            if (
                len(entries) + len(excluded)
                >= MAX_BACKUP_ENTRIES
            ):
                raise BackupInventoryError(
                    "Backup entry limit exceeded."
                )

            _validate_name(child.name)

            parts = parent_parts + (child.name,)
            relative = "/".join(parts)

            path = directory / child.name
            info = path.lstat()

            is_directory = stat.S_ISDIR(info.st_mode)

            if _excluded(
                scope,
                parts,
                is_directory,
            ):
                excluded.append(
                    f"{scope}/{relative}"
                )
                continue

            target = None

            if stat.S_ISREG(info.st_mode):
                kind = "file"
                size = info.st_size

            elif is_directory:
                kind = "directory"
                size = 0

            elif stat.S_ISLNK(info.st_mode):
                kind = "symlink"
                size = 0
                target = os.readlink(path)

                _validate_symlink(
                    root,
                    path,
                    target,
                )

            else:
                raise BackupInventoryError(
                    f"Unsupported backup entry: "
                    f"{scope}/{relative}"
                )

            entries.append(
                BackupEntry(
                    scope=scope,
                    relative_path=relative,
                    kind=kind,
                    size=size,
                    mode=stat.S_IMODE(info.st_mode),
                    device=info.st_dev,
                    inode=info.st_ino,
                    modified_ns=info.st_mtime_ns,
                    changed_ns=info.st_ctime_ns,
                    link_target=target,
                )
            )

            if is_directory:
                walk(path, parts)

            if _identity(info) != _identity(
                path.lstat()
            ):
                raise BackupInventoryError(
                    "Backup entry changed during scan."
                )

        if _identity(before) != _identity(
            directory.lstat()
        ):
            raise BackupInventoryError(
                "Backup directory changed during scan."
            )

    walk(root, ())

    if _identity(root_before) != _identity(
        root.lstat()
    ):
        raise BackupInventoryError(
            "Backup root changed during scan."
        )


def inspect_backup_inventory(
    program_root,
    runtime_root,
):
    """Inspect both backup scopes without writing data."""

    try:
        _validate_roots(
            program_root,
            runtime_root,
        )

        entries = []
        excluded = []

        _scan_scope(
            "program",
            program_root,
            entries,
            excluded,
        )

        _scan_scope(
            "runtime",
            runtime_root,
            entries,
            excluded,
        )

        entries.sort(
            key=lambda entry: (
                entry.scope,
                entry.relative_path,
            )
        )

        return BackupInventory(
            program_root=program_root,
            runtime_root=runtime_root,
            entries=tuple(entries),
            excluded=tuple(sorted(excluded)),
            total_bytes=sum(
                entry.size for entry in entries
            ),
            file_count=sum(
                entry.kind == "file"
                for entry in entries
            ),
            directory_count=sum(
                entry.kind == "directory"
                for entry in entries
            ),
            symlink_count=sum(
                entry.kind == "symlink"
                for entry in entries
            ),
        )

    except BackupInventoryError:
        raise

    except (
        OSError,
        ValueError,
        RuntimeError,
    ) as exc:
        raise BackupInventoryError(
            "Backup inventory inspection failed."
        ) from exc
