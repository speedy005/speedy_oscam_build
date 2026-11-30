"""Independent toolchain backup integrity verification."""

import hashlib
import json
import os
import stat

from dataclasses import dataclass

from .installation_metadata import open_directory


MANIFEST_FILENAME = ".speedy-integrity.json"

RESERVED_FILES = frozenset({
    ".speedy-backup.json",
    MANIFEST_FILENAME,
})

CHUNK_SIZE = 1024 * 1024


class BackupIntegrityError(ValueError):
    pass


@dataclass(frozen=True)
class TreeEntry:
    path: str
    kind: str
    mode: int
    size: int = 0
    sha256: str | None = None
    link_target: str | None = None


@dataclass(frozen=True)
class IntegrityReport:
    missing: tuple
    added: tuple
    changed: tuple

    @property
    def valid(self):
        return not (
            self.missing or self.added or self.changed
        )


def identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def hash_file(directory_fd, name, expected):
    fd = os.open(
        name,
        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
        dir_fd=directory_fd,
    )

    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())

        if (
            not stat.S_ISREG(before.st_mode)
            or identity(before) != identity(expected)
        ):
            raise BackupIntegrityError(
                "File changed before hashing."
            )

        digest = hashlib.sha256()
        total = 0

        while True:
            chunk = stream.read(CHUNK_SIZE)

            if not chunk:
                break

            total += len(chunk)
            digest.update(chunk)

        after = os.fstat(stream.fileno())

        if (
            identity(before) != identity(after)
            or total != before.st_size
        ):
            raise BackupIntegrityError(
                "File changed during hashing."
            )

    return digest.hexdigest()


def snapshot_tree(root, *, exclude_records=False):
    if type(exclude_records) is not bool:
        raise ValueError("Invalid exclusion option.")

    entries = []

    def walk(directory_fd, prefix="", depth=0):
        if depth > 128:
            raise BackupIntegrityError(
                "Directory nesting limit exceeded."
            )

        before = os.fstat(directory_fd)

        for name in sorted(os.listdir(directory_fd)):
            if not prefix and name in RESERVED_FILES:
                if exclude_records:
                    continue

                raise BackupIntegrityError(
                    "Reserved backup filename."
                )

            path = f"{prefix}/{name}" if prefix else name

            info = os.stat(
                name,
                dir_fd=directory_fd,
                follow_symlinks=False,
            )

            mode = stat.S_IMODE(info.st_mode)

            if mode & (stat.S_ISUID | stat.S_ISGID):
                raise BackupIntegrityError(
                    "Privileged file mode rejected."
                )

            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(
                    name, dir_fd=directory_fd
                )

                if os.path.isabs(target):
                    raise BackupIntegrityError(
                        "Absolute symbolic link rejected."
                    )

                parts = prefix.split("/") if prefix else []

                for part in target.split("/"):
                    if part in ("", "."):
                        continue

                    if part == "..":
                        if not parts:
                            raise BackupIntegrityError(
                                "External symbolic link."
                            )

                        parts.pop()
                    else:
                        parts.append(part)

                entries.append(TreeEntry(
                    path=path,
                    kind="symlink",
                    mode=mode,
                    link_target=target,
                ))

            elif stat.S_ISDIR(info.st_mode):
                entries.append(TreeEntry(
                    path=path,
                    kind="directory",
                    mode=mode,
                ))

                child_fd = os.open(
                    name,
                    os.O_RDONLY |
                    os.O_DIRECTORY |
                    os.O_NOFOLLOW,
                    dir_fd=directory_fd,
                )

                try:
                    if identity(os.fstat(child_fd)) != identity(info):
                        raise BackupIntegrityError(
                            "Directory changed."
                        )

                    walk(child_fd, path, depth + 1)

                finally:
                    os.close(child_fd)

            elif stat.S_ISREG(info.st_mode):
                entries.append(TreeEntry(
                    path=path,
                    kind="file",
                    mode=mode,
                    size=info.st_size,
                    sha256=hash_file(
                        directory_fd, name, info
                    ),
                ))

            else:
                raise BackupIntegrityError(
                    "Special file rejected."
                )

            current = os.stat(
                name,
                dir_fd=directory_fd,
                follow_symlinks=False,
            )

            if identity(current) != identity(info):
                raise BackupIntegrityError(
                    "Tree entry changed."
                )

        if identity(before) != identity(
            os.fstat(directory_fd)
        ):
            raise BackupIntegrityError(
                "Directory changed during inspection."
            )

    root_fd = open_directory(root)

    try:
        info = os.fstat(root_fd)
        mode = stat.S_IMODE(info.st_mode)

        if mode & (stat.S_ISUID | stat.S_ISGID):
            raise BackupIntegrityError(
                "Privileged root mode rejected."
            )

        entries.append(TreeEntry(
            path=".",
            kind="directory",
            mode=mode,
        ))

        walk(root_fd)

    finally:
        os.close(root_fd)

    return tuple(
        sorted(entries, key=lambda entry: entry.path)
    )


def compare_snapshots(expected, actual):
    expected = tuple(expected)
    actual = tuple(actual)

    old = {entry.path: entry for entry in expected}
    new = {entry.path: entry for entry in actual}

    if len(old) != len(expected) or len(new) != len(actual):
        raise BackupIntegrityError(
            "Duplicate snapshot paths."
        )

    return IntegrityReport(
        missing=tuple(sorted(old.keys() - new.keys())),
        added=tuple(sorted(new.keys() - old.keys())),
        changed=tuple(sorted(
            path
            for path in old.keys() & new.keys()
            if old[path] != new[path]
        )),
    )


def snapshot_digest(entries):
    from dataclasses import asdict

    payload = json.dumps(
        [
            asdict(entry)
            for entry in sorted(
                entries, key=lambda item: item.path
            )
        ],
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")

    return hashlib.sha256(payload).hexdigest()
