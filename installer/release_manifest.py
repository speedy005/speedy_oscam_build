"""Deterministic release inventory and file integrity checks."""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import os
import re
import stat

from app.core.version import parse_version, read_version
from installer import release_archive as policy


MANIFEST_SCHEMA = 1
MAX_MANIFEST_BYTES = 16 * 1024 * 1024


class ManifestError(ValueError):
    """Invalid or inconsistent release manifest."""


@dataclass(frozen=True)
class FileRecord:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ReleaseManifest:
    version: str
    files: tuple[FileRecord, ...]


def _validate_path(path):
    if not isinstance(path, str) or not path:
        raise ManifestError("Invalid manifest path.")

    from app.core.installation_layout import (
        require_production_release_path_clear,
    )

    try:
        require_production_release_path_clear(path)
    except ValueError as exc:
        raise ManifestError(str(exc)) from exc

    try:
        normalized = policy._member_path(
            policy.RELEASE_ROOT + "/" + path
        )
    except policy.ReleaseArchiveError as exc:
        raise ManifestError("Unsafe manifest path.") from exc

    if normalized != path:
        raise ManifestError("Noncanonical manifest path.")

    return path


def validate_manifest(manifest):
    if not isinstance(manifest, ReleaseManifest):
        raise ManifestError("Invalid manifest type.")

    try:
        parse_version(manifest.version)
    except ValueError as exc:
        raise ManifestError("Invalid release version.") from exc

    if (
        not isinstance(manifest.files, tuple)
        or len(manifest.files) > policy.MAX_MEMBERS
    ):
        raise ManifestError("Invalid manifest inventory.")

    paths = set()
    aliases = {}
    total = 0

    for record in manifest.files:
        if not isinstance(record, FileRecord):
            raise ManifestError("Invalid file record.")

        path = _validate_path(record.path)

        if path in paths:
            raise ManifestError("Duplicate manifest path.")

        parts = path.split("/")

        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])

            if aliases.setdefault(
                prefix.casefold(), prefix
            ) != prefix:
                raise ManifestError("Path case collision.")

        if (
            type(record.size) is not int
            or not 0 <= record.size <= policy.MAX_FILE_BYTES
        ):
            raise ManifestError("Invalid file size.")

        if (
            not isinstance(record.sha256, str)
            or re.fullmatch(
                r"[0-9a-f]{64}", record.sha256
            ) is None
        ):
            raise ManifestError("Invalid file checksum.")

        paths.add(path)
        total += record.size

        if total > policy.MAX_EXTRACTED_BYTES:
            raise ManifestError("Manifest size limit exceeded.")

    for path in paths:
        parts = path.split("/")

        for depth in range(1, len(parts)):
            if "/".join(parts[:depth]) in paths:
                raise ManifestError("File used as directory.")

    if not policy.REQUIRED_FILES.issubset(paths):
        raise ManifestError("Required release files missing.")

    return manifest


def _file_record(root, relative):
    _validate_path(relative)

    path = root / relative
    current = root

    for component in relative.split("/")[:-1]:
        current = current / component

        if current.is_symlink() or not current.is_dir():
            raise ManifestError("Unsafe file parent.")

    descriptor = os.open(
        path,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC,
    )

    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())

        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or not 0 <= before.st_size <= policy.MAX_FILE_BYTES
        ):
            raise ManifestError("Unsafe release file.")

        digest = hashlib.sha256()
        total = 0

        while chunk := stream.read(1024 * 1024):
            total += len(chunk)

            if total > policy.MAX_FILE_BYTES:
                raise ManifestError("File size limit exceeded.")

            digest.update(chunk)

        after = os.fstat(stream.fileno())
        current = path.lstat()

        def identity(info):
            return (
                info.st_dev,
                info.st_ino,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
                info.st_nlink,
            )

        if (
            identity(before) != identity(after)
            or identity(after) != identity(current)
            or total != before.st_size
        ):
            raise ManifestError("File changed during hashing.")

        return FileRecord(
            relative,
            total,
            digest.hexdigest(),
        )


def create_manifest(root: Path) -> ReleaseManifest:
    """Inventory a clean, privately staged release tree."""

    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root == Path("/")
        or root.resolve() != root
        or not root.is_dir()
    ):
        raise ManifestError("Unsafe release directory.")

    records = []
    total = 0
    entries = 0

    def walk_error(error):
        raise error

    try:
        for directory, folders, names in os.walk(
            root,
            followlinks=False,
            onerror=walk_error,
        ):
            parent = Path(directory)

            for name in folders + names:
                entries += 1

                if entries > policy.MAX_MEMBERS:
                    raise ManifestError(
                        "Release entry limit exceeded."
                    )

                path = parent / name
                relative = path.relative_to(root).as_posix()

                _validate_path(relative)

                info = path.lstat()

                if name in folders:
                    if not stat.S_ISDIR(info.st_mode):
                        raise ManifestError(
                            "Unsafe release directory entry."
                        )
                    continue

                record = _file_record(root, relative)
                total += record.size

                if total > policy.MAX_EXTRACTED_BYTES:
                    raise ManifestError(
                        "Release size limit exceeded."
                    )

                records.append(record)

        manifest = ReleaseManifest(
            read_version(root / "VERSION"),
            tuple(sorted(records, key=lambda item: item.path)),
        )

        return validate_manifest(manifest)

    except OSError as exc:
        raise ManifestError(
            "Release inventory failed."
        ) from exc

    except ValueError as exc:
        if isinstance(exc, ManifestError):
            raise
        raise ManifestError("Invalid release metadata.") from exc


def manifest_bytes(manifest):
    validate_manifest(manifest)

    data = {
        "schema": MANIFEST_SCHEMA,
        "version": manifest.version,
        "files": [
            {
                "path": item.path,
                "size": item.size,
                "sha256": item.sha256,
            }
            for item in sorted(
                manifest.files,
                key=lambda item: item.path,
            )
        ],
    }

    raw = (
        json.dumps(
            data,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ) + chr(10)
    ).encode("ascii")

    if len(raw) > MAX_MANIFEST_BYTES:
        raise ManifestError("Manifest exceeds size limit.")

    return raw


def parse_manifest(raw):
    if (
        not isinstance(raw, bytes)
        or not 0 < len(raw) <= MAX_MANIFEST_BYTES
    ):
        raise ManifestError("Invalid manifest input.")

    def unique_object(pairs):
        result = {}

        for key, value in pairs:
            if key in result:
                raise ManifestError("Duplicate JSON key.")

            result[key] = value

        return result

    try:
        data = json.loads(
            raw.decode("ascii"),
            object_pairs_hook=unique_object,
        )

        if (
            not isinstance(data, dict)
            or set(data) != {"schema", "version", "files"}
            or type(data["schema"]) is not int
            or data["schema"] != MANIFEST_SCHEMA
            or not isinstance(data["files"], list)
            or len(data["files"]) > policy.MAX_MEMBERS
        ):
            raise ManifestError("Invalid manifest schema.")

        records = []

        for item in data["files"]:
            if (
                not isinstance(item, dict)
                or set(item) != {"path", "size", "sha256"}
            ):
                raise ManifestError("Invalid file record schema.")

            records.append(FileRecord(**item))

        manifest = ReleaseManifest(
            data["version"],
            tuple(records),
        )

        validate_manifest(manifest)

        return ReleaseManifest(
            manifest.version,
            tuple(sorted(records, key=lambda item: item.path)),
        )

    except (ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, ManifestError):
            raise
        raise ManifestError("Invalid manifest document.") from exc


def compare_manifests(previous, current):
    validate_manifest(previous)
    validate_manifest(current)

    old = {item.path: item for item in previous.files}
    new = {item.path: item for item in current.files}

    common = old.keys() & new.keys()

    return {
        "previous_version": previous.version,
        "current_version": current.version,
        "added": tuple(sorted(new.keys() - old.keys())),
        "removed": tuple(sorted(old.keys() - new.keys())),
        "changed": tuple(sorted(
            path for path in common
            if old[path] != new[path]
        )),
        "unchanged": tuple(sorted(
            path for path in common
            if old[path] == new[path]
        )),
    }


def verify_manifest(root, expected):
    validate_manifest(expected)

    actual = create_manifest(root)
    changes = compare_manifests(expected, actual)

    if (
        actual.version != expected.version
        or changes["added"]
        or changes["removed"]
        or changes["changed"]
    ):
        raise ManifestError("Release integrity mismatch.")

    return actual


def verify_local_installed_program(root, expected):
    """Verify a local installed program independently of its venv."""
    from installer.installed_file_integrity import (
        ExpectedInstalledFile,
        verify_installed_files,
    )

    from app.core.installation_layout import (
        PRODUCTION_INSTALLATION_MARKER,
        is_protected_production_program_path,
        _inspect_production_marker_at_program,
    )

    validate_manifest(expected)

    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root.name != "speedy_oscam_build"
        or root.resolve(strict=True) != root
        or not root.is_dir()
    ):
        raise ManifestError("Unsafe local program root.")

    records = tuple(
        ExpectedInstalledFile(
            relative_path=item.path,
            size=item.size,
            sha256=item.sha256,
        )
        for item in expected.files
    )

    names = {item.relative_path for item in records}
    if any(
        is_protected_production_program_path(name)
        for name in names
    ):
        raise ManifestError(
            "Manifest overlaps protected installation object."
        )

    directories = set()

    for name in names:
        parts = name.split("/")
        for depth in range(1, len(parts)):
            directories.add("/".join(parts[:depth]))

    if ".venv" in names or ".venv" in directories:
        raise ManifestError("Environment included in program manifest.")

    def inspect():
        observed = set()
        observed_dirs = set()
        identities = {}
        entries = 0

        pending = [(root, "")]

        while pending:
            directory, prefix = pending.pop()
            before = directory.lstat()

            if (
                not stat.S_ISDIR(before.st_mode)
                or directory.resolve(strict=True) != directory
                or before.st_uid != os.geteuid()
                or before.st_mode & 0o022
            ):
                raise ManifestError("Unsafe program directory.")

            with os.scandir(directory) as listing:
                for entry in listing:
                    entries += 1

                    if entries > policy.MAX_MEMBERS:
                        raise ManifestError("Program inventory limit exceeded.")

                    relative = (
                        prefix + "/" + entry.name
                        if prefix else entry.name
                    )

                    info = entry.stat(follow_symlinks=False)

                    if (
                        info.st_uid != os.geteuid()
                        or info.st_mode & 0o022
                    ):
                        raise ManifestError("Unsafe program permissions.")

                    if relative == PRODUCTION_INSTALLATION_MARKER:
                        try:
                            marker_identity = (
                                _inspect_production_marker_at_program(root)
                            )
                        except (OSError, ValueError, RuntimeError) as exc:
                            raise ManifestError(
                                "Invalid protected installation marker."
                            ) from exc

                        observed_identity = (
                            info.st_dev,
                            info.st_ino,
                            info.st_uid,
                            info.st_gid,
                            info.st_mode,
                            info.st_nlink,
                            info.st_size,
                            info.st_mtime_ns,
                            info.st_ctime_ns,
                        )

                        if marker_identity != observed_identity:
                            raise ManifestError(
                                "Protected installation marker changed."
                            )

                        identities[relative] = marker_identity
                        continue

                    if relative == ".venv":
                        if not stat.S_ISDIR(info.st_mode):
                            raise ManifestError("Unsafe environment root.")

                        identities[relative] = (
                            info.st_dev,
                            info.st_ino,
                            info.st_mode,
                            info.st_uid,
                        )
                        continue

                    if relative in directories:
                        if not stat.S_ISDIR(info.st_mode):
                            raise ManifestError("Unsafe program directory entry.")

                        observed_dirs.add(relative)
                        pending.append(
                            (directory / entry.name, relative)
                        )
                        continue

                    if (
                        relative not in names
                        or not stat.S_ISREG(info.st_mode)
                        or info.st_nlink != 1
                    ):
                        raise ManifestError("Unexpected or unsafe program entry.")

                    observed.add(relative)
                    identities[relative] = (
                        info.st_dev,
                        info.st_ino,
                        info.st_mode,
                        info.st_uid,
                        info.st_size,
                        info.st_mtime_ns,
                        info.st_ctime_ns,
                        info.st_nlink,
                    )

            after = directory.lstat()

            def identity(info):
                return (
                    info.st_dev,
                    info.st_ino,
                    info.st_mode,
                    info.st_uid,
                    info.st_mtime_ns,
                    info.st_ctime_ns,
                )

            if identity(before) != identity(after):
                raise ManifestError("Program directory changed.")

            identities["directory:" + prefix] = identity(after)

        if observed != names or observed_dirs != directories:
            raise ManifestError("Incomplete program inventory.")

        if ".venv" not in identities:
            raise ManifestError("Python environment missing.")

        return identities

    first = inspect()
    verified = verify_installed_files(root, records)

    if (
        verified.expected_files_verified is not True
        or verified.verified_files != len(records)
        or verified.verified_bytes != sum(item.size for item in records)
        or verified.installation_complete is not False
        or verified.startup_authorized is not False
        or verified.production_authorized is not False
    ):
        raise ManifestError("Invalid program verification evidence.")

    if read_version(root / "VERSION") != expected.version:
        raise ManifestError("Installed program version mismatch.")

    if inspect() != first:
        raise ManifestError("Program inventory changed.")

    if verify_installed_files(root, records) != verified:
        raise ManifestError("Program integrity changed.")

    if inspect() != first:
        raise ManifestError("Program inventory changed.")

    return verified
