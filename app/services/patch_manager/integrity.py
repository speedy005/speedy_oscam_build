"""Workspace integrity snapshots for patch dry-runs."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import os
import stat

from .transaction import (
    PatchTransactionError,
    validate_staged_workspace,
)


CHUNK_SIZE = 1024 * 1024


class WorkspaceIntegrityError(PatchTransactionError):
    """Unexpected workspace modification detected."""


@dataclass(frozen=True)
class WorkspaceEntry:
    path: str
    kind: str
    mode: int
    size: int = 0
    sha256: str | None = None


@dataclass(frozen=True)
class WorkspaceSnapshot:
    entries: tuple[WorkspaceEntry, ...]

    @property
    def file_count(self) -> int:
        return sum(
            entry.kind == "file"
            for entry in self.entries
        )

    @property
    def directory_count(self) -> int:
        return sum(
            entry.kind == "directory"
            for entry in self.entries
        )


def _file_snapshot(
    directory_fd: int,
    name: str,
    relative: str,
) -> WorkspaceEntry:

    fd = os.open(
        name,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
        dir_fd=directory_fd,
    )

    try:
        before = os.fstat(fd)

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_mode & (
                stat.S_ISUID | stat.S_ISGID
            )
        ):
            raise WorkspaceIntegrityError(
                "Unsafe workspace file."
            )

        digest = hashlib.sha256()
        size = 0

        while True:
            chunk = os.read(fd, CHUNK_SIZE)

            if not chunk:
                break

            digest.update(chunk)
            size += len(chunk)

            if size > before.st_size:
                raise WorkspaceIntegrityError(
                    "File changed during snapshot."
                )

        after = os.fstat(fd)

        if (
            before.st_dev != after.st_dev
            or before.st_ino != after.st_ino
            or before.st_mode != after.st_mode
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
            or before.st_nlink != after.st_nlink
            or size != before.st_size
        ):
            raise WorkspaceIntegrityError(
                "File changed during snapshot."
            )

        return WorkspaceEntry(
            path=relative,
            kind="file",
            mode=stat.S_IMODE(before.st_mode),
            size=size,
            sha256=digest.hexdigest(),
        )

    finally:
        os.close(fd)


def snapshot_workspace(
    workspace: Path,
) -> WorkspaceSnapshot:
    """Capture file contents, paths and permissions."""

    root = Path(workspace).absolute()

    validate_staged_workspace(root)

    entries = []

    flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    def visit(directory_fd, prefix=""):
        before = os.fstat(directory_fd)

        entries.append(
            WorkspaceEntry(
                path=prefix or ".",
                kind="directory",
                mode=stat.S_IMODE(before.st_mode),
            )
        )

        with os.scandir(directory_fd) as listing:
            names = sorted(
                entry.name for entry in listing
            )

        for name in names:
            if name.casefold() in {
                ".git", ".svn", ".hg"
            }:
                raise WorkspaceIntegrityError(
                    "Repository metadata rejected."
                )

            relative = (
                f"{prefix}/{name}"
                if prefix else name
            )

            info = os.stat(
                name,
                dir_fd=directory_fd,
                follow_symlinks=False,
            )

            if stat.S_ISDIR(info.st_mode):
                child_fd = os.open(
                    name,
                    flags,
                    dir_fd=directory_fd,
                )

                try:
                    visit(child_fd, relative)
                finally:
                    os.close(child_fd)

            elif stat.S_ISREG(info.st_mode):
                entries.append(
                    _file_snapshot(
                        directory_fd,
                        name,
                        relative,
                    )
                )

            else:
                raise WorkspaceIntegrityError(
                    "Unsafe workspace entry."
                )

        after = os.fstat(directory_fd)

        if (
            before.st_mode != after.st_mode
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
        ):
            raise WorkspaceIntegrityError(
                "Directory changed during snapshot."
            )

    fd = None

    try:
        fd = os.open("/", flags)

        for component in root.parts[1:]:
            next_fd = os.open(
                component,
                flags,
                dir_fd=fd,
            )

            os.close(fd)
            fd = next_fd

        visit(fd)

    except OSError as exc:
        raise WorkspaceIntegrityError(
            "Workspace snapshot failed."
        ) from exc

    finally:
        if fd is not None:
            os.close(fd)

    return WorkspaceSnapshot(
        entries=tuple(
            sorted(
                entries,
                key=lambda entry: entry.path,
            )
        )
    )


def compare_snapshots(
    before: WorkspaceSnapshot,
    after: WorkspaceSnapshot,
) -> dict[str, list[str]]:
    """Describe additions, removals and modifications."""

    old = {
        entry.path: entry
        for entry in before.entries
    }

    new = {
        entry.path: entry
        for entry in after.entries
    }

    return {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "modified": sorted(
            path
            for path in old.keys() & new.keys()
            if old[path] != new[path]
        ),
    }


def assert_workspace_unchanged(
    before: WorkspaceSnapshot,
    after: WorkspaceSnapshot,
) -> None:

    changes = compare_snapshots(before, after)

    if any(changes.values()):
        counts = ", ".join(
            f"{kind}={len(paths)}"
            for kind, paths in changes.items()
        )

        raise WorkspaceIntegrityError(
            f"Dry-run modified workspace: {counts}"
        )
