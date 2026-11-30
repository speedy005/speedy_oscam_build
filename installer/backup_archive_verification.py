"""Independent, read-only verification of backup archives."""

from dataclasses import dataclass
from pathlib import Path
import gzip
import hashlib
import json
import os
import re
import stat
import tarfile
import zlib

from installer.backup_manifest import (
    MAX_MANIFEST_BYTES,
    _open_parent,
)

from installer.backup_inventory import (
    MAX_BACKUP_ENTRIES,
    MAX_BACKUP_DEPTH,
    RUNTIME_CONTROL_FILES,
)

from installer.backup_archive import (
    MANIFEST_NAME,
    CHECKSUM_NAME,
)


CHUNK_SIZE = 128 * 1024
MAX_ARCHIVE_BYTES = 128 * 1024**3
MAX_CONTENT_BYTES = 128 * 1024**3
DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")


class BackupArchiveVerificationError(ValueError):
    """Backup archive integrity verification failed."""


@dataclass(frozen=True)
class VerifiedBackupArchive:
    path: Path
    size: int
    sha256: str
    manifest_sha256: str
    file_count: int
    directory_count: int
    symlink_count: int
    total_bytes: int
    archive_hash_verified: bool = True
    manifest_hash_verified: bool = True
    member_hashes_verified: bool = True
    member_inventory_verified: bool = True
    external_digest_verified: bool = False
    authenticity_verified: bool = False
    extraction_performed: bool = False
    publication_authorized: bool = False
    restore_authorized: bool = False
    network_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise BackupArchiveVerificationError(message)


def _valid_digest(value):
    return (
        isinstance(value, str)
        and DIGEST_PATTERN.fullmatch(value) is not None
    )


def _unique_object(pairs):
    result = {}

    for key, value in pairs:
        _require(
            key not in result,
            "Duplicate manifest key.",
        )

        result[key] = value

    return result


def _safe_parts(value):
    _require(
        isinstance(value, str)
        and 0 < len(value) <= 4096,
        "Invalid archive path.",
    )

    parts = value.split("/")

    _require(
        len(parts) <= MAX_BACKUP_DEPTH
        and all(
            part
            and part not in {".", ".."}
            and "\\" not in part
            and all(
                ord(character) >= 32
                and ord(character) != 127
                for character in part
            )
            for part in parts
        ),
        "Unsafe archive path.",
    )

    value.encode("utf-8")

    return parts


def _require_unreserved_path(scope, parts):
    """Reject internal runtime controls in restored content."""
    _require(
        scope != "runtime"
        or not parts
        or parts[0] not in RUNTIME_CONTROL_FILES,
        "Reserved runtime control path.",
    )


def _resolve_link(parent, target):
    _require(
        isinstance(target, str)
        and 0 < len(target) <= 4096
        and not target.startswith("/")
        and "\\" not in target
        and all(
            ord(character) >= 32
            and ord(character) != 127
            for character in target
        ),
        "Unsafe symbolic link target.",
    )

    target.encode("utf-8")

    parts = list(parent)

    for part in target.split("/"):
        if part in {"", "."}:
            continue

        if part == "..":
            _require(
                bool(parts),
                "Symbolic link escapes scope.",
            )
            parts.pop()

        else:
            parts.append(part)

    return tuple(parts)


def _verify_links(entries):
    for key, entry in entries.items():
        if entry["kind"] != "symlink":
            continue

        scope, relative = key

        pending = list(
            relative.split("/")[:-1]
        ) + entry["link_target"].split("/")

        resolved = []
        expansions = 0

        while pending:
            part = pending.pop(0)

            if part in {"", "."}:
                continue

            if part == "..":
                _require(
                    bool(resolved),
                    "Symbolic link chain escapes scope.",
                )

                resolved.pop()
                continue

            resolved.append(part)
            _require_unreserved_path(scope, resolved)

            candidate = entries.get(
                (scope, "/".join(resolved))
            )

            if (
                candidate is not None
                and candidate["kind"] == "symlink"
            ):
                expansions += 1

                _require(
                    expansions <= 40,
                    "Symbolic link cycle or excessive chain.",
                )

                resolved.pop()

                pending = (
                    candidate["link_target"].split("/")
                    + pending
                )


def _parse_manifest(raw):
    _require(
        0 < len(raw) <= MAX_MANIFEST_BYTES,
        "Invalid manifest size.",
    )

    document = json.loads(
        raw.decode("ascii"),
        object_pairs_hook=_unique_object,
    )

    expected_keys = {
        "schema",
        "format",
        "hash_algorithm",
        "total_bytes",
        "file_count",
        "directory_count",
        "symlink_count",
        "excluded",
        "entries",
    }

    _require(
        isinstance(document, dict)
        and set(document) == expected_keys,
        "Invalid manifest structure.",
    )

    _require(
        type(document["schema"]) is int
        and document["schema"] == 1
        and document["format"]
            == "speedy-oscam-build-backup"
        and document["hash_algorithm"] == "sha256",
        "Unsupported manifest format.",
    )

    canonical = (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        + b"\n"
    )

    _require(
        canonical == raw,
        "Noncanonical backup manifest.",
    )

    members = document["entries"]
    excluded = document["excluded"]

    _require(
        isinstance(members, list)
        and isinstance(excluded, list)
        and len(members) + len(excluded)
            <= MAX_BACKUP_ENTRIES,
        "Manifest entry limit exceeded.",
    )

    for field in (
        "total_bytes",
        "file_count",
        "directory_count",
        "symlink_count",
    ):
        _require(
            type(document[field]) is int
            and document[field] >= 0,
            "Invalid manifest counter.",
        )

    _require(
        document["total_bytes"] <= MAX_CONTENT_BYTES,
        "Backup content limit exceeded.",
    )

    entries = {}
    counts = {
        "file": 0,
        "directory": 0,
        "symlink": 0,
    }

    total = 0

    for entry in members:
        _require(
            isinstance(entry, dict)
            and set(entry) == {
                "scope",
                "path",
                "kind",
                "size",
                "mode",
                "sha256",
                "link_target",
            },
            "Invalid manifest entry.",
        )

        scope = entry["scope"]
        kind = entry["kind"]
        relative = entry["path"]

        _require(
            scope in ("program", "runtime")
            and kind in ("file", "directory", "symlink"),
            "Invalid entry scope or kind.",
        )

        parts = _safe_parts(relative)
        _require_unreserved_path(scope, parts)

        _require(
            type(entry["size"]) is int
            and entry["size"] >= 0
            and type(entry["mode"]) is int
            and 0 <= entry["mode"] <= 0o777,
            "Invalid entry metadata.",
        )

        key = (scope, relative)

        _require(
            key not in entries,
            "Duplicate manifest path.",
        )

        if kind == "file":
            _require(
                _valid_digest(entry["sha256"])
                and entry["link_target"] is None,
                "Invalid file checksum.",
            )

            total += entry["size"]

            _require(
                total <= MAX_CONTENT_BYTES,
                "Backup content limit exceeded.",
            )

        else:
            _require(
                entry["size"] == 0
                and entry["sha256"] is None,
                "Invalid nonfile metadata.",
            )

            if kind == "symlink":
                resolved = _resolve_link(
                    parts[:-1],
                    entry["link_target"],
                )

                _require_unreserved_path(scope, resolved)

            else:
                _require(
                    entry["link_target"] is None,
                    "Invalid directory metadata.",
                )

        counts[kind] += 1
        entries[key] = entry

    _require(
        list(entries) == sorted(entries),
        "Unsorted manifest inventory.",
    )

    for scope, relative in entries:
        parts = relative.split("/")

        for index in range(1, len(parts)):
            parent = entries.get(
                (scope, "/".join(parts[:index]))
            )

            _require(
                parent is not None
                and parent["kind"] == "directory",
                "Invalid manifest parent directory.",
            )

    _verify_links(entries)

    excluded_keys = set()

    for value in excluded:
        _require(
            isinstance(value, str)
            and "/" in value,
            "Invalid excluded path.",
        )

        scope, relative = value.split("/", 1)

        _require(
            scope in ("program", "runtime"),
            "Invalid excluded scope.",
        )

        _safe_parts(relative)

        key = (scope, relative)

        _require(
            key not in excluded_keys
            and key not in entries,
            "Conflicting excluded path.",
        )

        excluded_keys.add(key)

    for scope, relative in entries:
        parts = relative.split("/")

        for index in range(1, len(parts)):
            _require(
                (scope, "/".join(parts[:index]))
                    not in excluded_keys,
                "Entry inside excluded directory.",
            )

    _require(
        excluded == sorted(excluded),
        "Unsorted exclusions.",
    )

    _require(
        total == document["total_bytes"]
        and counts["file"] == document["file_count"]
        and counts["directory"]
            == document["directory_count"]
        and counts["symlink"]
            == document["symlink_count"],
        "Manifest counters do not match.",
    )

    return document, entries


def _verify_metadata(member, name, kind, mode, size):
    expected_type = {
        "file": tarfile.REGTYPE,
        "directory": tarfile.DIRTYPE,
        "symlink": tarfile.SYMTYPE,
    }[kind]

    _require(
        member is not None
        and member.name == name
        and member.type == expected_type
        and member.mode == mode
        and member.size == size
        and member.uid == 0
        and member.gid == 0
        and member.mtime == 0
        and member.uname == ""
        and member.gname == ""
        and not member.sparse,
        "Archive member metadata mismatch.",
    )

    _require(
        set(member.pax_headers)
        <= {"path", "linkpath", "size"},
        "Unsupported PAX metadata.",
    )

    if kind != "symlink":
        _require(
            member.linkname == "",
            "Unexpected archive link target.",
        )


def _read_metadata(archive, name, limit):
    member = archive.next()

    _require(
        member is not None
        and 0 < member.size <= limit,
        "Invalid archive metadata size.",
    )

    _verify_metadata(
        member,
        name,
        "file",
        0o600,
        member.size,
    )

    with archive.extractfile(member) as stream:
        raw = stream.read(limit + 1)

    _require(
        len(raw) == member.size,
        "Incomplete archive metadata.",
    )

    return raw


def _verify_member(archive, member, entry):
    name = (
        entry["scope"]
        + "/"
        + entry["path"]
    )

    _verify_metadata(
        member,
        name,
        entry["kind"],
        entry["mode"],
        entry["size"],
    )

    if entry["kind"] == "symlink":
        _require(
            member.linkname == entry["link_target"],
            "Symbolic link target mismatch.",
        )

    elif entry["kind"] == "file":
        digest = hashlib.sha256()
        total = 0

        with archive.extractfile(member) as stream:
            while True:
                chunk = stream.read(CHUNK_SIZE)

                if not chunk:
                    break

                total += len(chunk)

                _require(
                    total <= entry["size"],
                    "Archive member exceeds expected size.",
                )

                digest.update(chunk)

        _require(
            total == entry["size"]
            and digest.hexdigest() == entry["sha256"],
            "Archive member checksum mismatch.",
        )


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _hash_stream(stream, expected_size):
    stream.seek(0)

    digest = hashlib.sha256()
    total = 0

    while True:
        chunk = stream.read(CHUNK_SIZE)

        if not chunk:
            break

        total += len(chunk)

        _require(
            total <= expected_size,
            "Archive grew during verification.",
        )

        digest.update(chunk)

    _require(
        total == expected_size,
        "Archive size changed.",
    )

    return digest.hexdigest()


class _BoundedReader:
    """Limit decompressed bytes consumed by the TAR parser."""

    def __init__(self, stream, limit):
        self.stream = stream
        self.limit = limit
        self.total = 0

    def read(self, size=-1):
        remaining = self.limit - self.total

        if size < 0:
            size = CHUNK_SIZE

        data = self.stream.read(
            min(size, remaining + 1)
        )

        self.total += len(data)

        _require(
            self.total <= self.limit,
            "Decompressed archive limit exceeded.",
        )

        return data


def _verify_contents(stream, progress):
    stream.seek(0)

    with gzip.GzipFile(
        fileobj=stream,
        mode="rb",
    ) as compressed:

        bounded = _BoundedReader(
            compressed,
            MAX_CONTENT_BYTES
            + MAX_MANIFEST_BYTES
            + MAX_BACKUP_ENTRIES * 16384
            + 1024 * 1024,
        )

        with tarfile.open(
            fileobj=bounded,
            mode="r|",
            bufsize=512,
        ) as archive:

            raw = _read_metadata(
                archive,
                MANIFEST_NAME,
                MAX_MANIFEST_BYTES,
            )

            checksum = _read_metadata(
                archive,
                CHECKSUM_NAME,
                65,
            )

            manifest_digest = hashlib.sha256(
                raw
            ).hexdigest()

            _require(
                checksum == (
                    manifest_digest + "\n"
                ).encode("ascii"),
                "Embedded manifest checksum mismatch.",
            )

            document, entries = _parse_manifest(raw)

            for scope in ("program", "runtime"):
                _verify_metadata(
                    archive.next(),
                    scope,
                    "directory",
                    0o700,
                    0,
                )

            total = len(entries)

            if progress is not None:
                progress(
                    "backup_archive_verification",
                    0,
                    total,
                )

            for completed, entry in enumerate(
                entries.values(),
                start=1,
            ):
                member = archive.next()

                _verify_member(
                    archive,
                    member,
                    entry,
                )

                if progress is not None:
                    progress(
                        "backup_archive_verification",
                        completed,
                        total,
                    )

            _require(
                archive.next() is None,
                "Unexpected additional archive member.",
            )

            # Consume the remaining TAR padding and force
            # gzip CRC and end-of-stream verification.
            #
            # bufsize=512 keeps the TAR reader aligned
            # with the underlying decompression stream.

            trailing = 0

            while True:
                chunk = bounded.read(CHUNK_SIZE)

                if not chunk:
                    break

                trailing += len(chunk)

                _require(
                    trailing <= 10240
                    and not any(chunk),
                    "Unexpected trailing archive data.",
                )

            _require(
                trailing >= 512,
                "Missing TAR end marker.",
            )

    return document, manifest_digest, raw


def verify_backup_archive(
    path,
    *,
    expected_sha256=None,
    expected_manifest_sha256=None,
    progress=None,
    include_manifest=False,
):
    """Verify an archive without extracting filesystem entries."""

    _require(
        type(include_manifest) is bool,
        "Invalid manifest return option.",
    )

    _require(
        not include_manifest
        or (
            _valid_digest(expected_sha256)
            and _valid_digest(expected_manifest_sha256)
        ),
        "Bound archive and manifest checksums required.",
    )

    _require(
        isinstance(path, Path)
        and path.is_absolute()
        and path.resolve() == path
        and ".." not in path.parts,
        "Invalid archive path.",
    )

    for digest in (
        expected_sha256,
        expected_manifest_sha256,
    ):
        _require(
            digest is None or _valid_digest(digest),
            "Invalid expected checksum.",
        )

    _require(
        progress is None or callable(progress),
        "Invalid progress callback.",
    )

    try:
        parent, name = _open_parent(
            path.parent,
            path.name,
        )

        try:
            descriptor = os.open(
                name,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC,
                dir_fd=parent,
            )

            with os.fdopen(descriptor, "rb") as stream:
                before = os.fstat(stream.fileno())

                _require(
                    stat.S_ISREG(before.st_mode)
                    and before.st_uid == os.geteuid()
                    and before.st_nlink == 1
                    and stat.S_IMODE(before.st_mode) == 0o600
                    and 0 < before.st_size <= MAX_ARCHIVE_BYTES,
                    "Unsafe archive file.",
                )

                digest = _hash_stream(
                    stream,
                    before.st_size,
                )

                _require(
                    expected_sha256 is None
                    or digest == expected_sha256,
                    "External archive checksum mismatch.",
                )

                document, manifest_digest, manifest_raw = _verify_contents(
                    stream,
                    progress,
                )

                _require(
                    expected_manifest_sha256 is None
                    or manifest_digest
                        == expected_manifest_sha256,
                    "External manifest checksum mismatch.",
                )

                _require(
                    _hash_stream(
                        stream,
                        before.st_size,
                    ) == digest,
                    "Archive content changed.",
                )

                after = os.fstat(stream.fileno())

                current = os.stat(
                    name,
                    dir_fd=parent,
                    follow_symlinks=False,
                )

                _require(
                    _identity(before) == _identity(after)
                    and _identity(before) == _identity(current)
                    and _identity(before)
                        == _identity(path.lstat()),
                    "Archive identity changed.",
                )

                result = VerifiedBackupArchive(
                    path=path,
                    size=before.st_size,
                    sha256=digest,
                    manifest_sha256=manifest_digest,
                    file_count=document["file_count"],
                    directory_count=document["directory_count"],
                    symlink_count=document["symlink_count"],
                    total_bytes=document["total_bytes"],
                    external_digest_verified=(
                        expected_sha256 is not None
                    ),
                )

                if include_manifest:
                    return result, manifest_raw

                return result

        finally:
            os.close(parent)

    except BackupArchiveVerificationError:
        raise

    except (
        OSError,
        ValueError,
        TypeError,
        UnicodeError,
        RecursionError,
        EOFError,
        tarfile.TarError,
        zlib.error,
    ) as exc:
        raise BackupArchiveVerificationError(
            "Backup archive verification failed."
        ) from exc
