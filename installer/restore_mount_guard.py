"""Reject mounted subtrees before grouped restore exchanges."""

import os
import re
import stat

from pathlib import Path


class RestoreMountGuardError(ValueError):
    """Unsafe or unavailable mount information."""


MAX_MOUNTINFO_BYTES = 16 * 1024 * 1024

ESCAPES = {
    b"040": b" ",
    b"011": b"\t",
    b"012": b"\n",
    b"134": b"\\",
}


def _decode_mount_path(value):
    def decode(match):
        code = match.group(1)

        if code not in ESCAPES:
            raise RestoreMountGuardError(
                "Unsupported mount path escape."
            )

        return ESCAPES[code]

    raw = re.sub(
        rb"\\([0-7]{3})",
        decode,
        value,
    )

    path = Path(os.fsdecode(raw))

    if (
        not path.is_absolute()
        or ".." in path.parts
        or b"\x00" in raw
    ):
        raise RestoreMountGuardError(
            "Invalid mount path."
        )

    return path


def parse_mountinfo(raw):
    if (
        not isinstance(raw, bytes)
        or not raw
        or len(raw) > MAX_MOUNTINFO_BYTES
        or not raw.endswith(b"\n")
    ):
        raise RestoreMountGuardError(
            "Invalid mount information."
        )

    mounts = set()
    identifiers = set()

    for line in raw.split(b"\n")[:-1]:
        fields = line.split(b" ")

        try:
            separator = fields.index(b"-", 6)
        except ValueError as exc:
            raise RestoreMountGuardError(
                "Malformed mount record."
            ) from exc

        if (
            len(fields) < 10
            or separator < 6
            or len(fields) != separator + 4
            or not fields[0].isdigit()
            or not fields[1].isdigit()
            or not re.fullmatch(
                rb"[0-9]+:[0-9]+", fields[2]
            )
        ):
            raise RestoreMountGuardError(
                "Malformed mount record."
            )

        identifier = int(fields[0])

        if identifier in identifiers:
            raise RestoreMountGuardError(
                "Duplicate mount identifier."
            )

        identifiers.add(identifier)

        mounts.add(
            _decode_mount_path(fields[4])
        )

    if Path("/") not in mounts:
        raise RestoreMountGuardError(
            "Root mount information missing."
        )

    return frozenset(mounts)


def read_mountpoints():
    try:
        with open(
            "/proc/self/mountinfo", "rb"
        ) as stream:
            raw = stream.read(
                MAX_MOUNTINFO_BYTES + 1
            )

        return parse_mountinfo(raw)

    except OSError as exc:
        raise RestoreMountGuardError(
            "Mount information unavailable."
        ) from exc


def require_unmounted_exchange(root, name):
    """Reject mountpoints at or below an exchange entry."""

    if (
        not isinstance(root, Path)
        or not root.is_absolute()
        or root == Path("/")
        or root.resolve() != root
        or not root.is_dir()
    ):
        raise RestoreMountGuardError(
            "Invalid exchange root."
        )

    if (
        not isinstance(name, str)
        or name in {"", ".", ".."}
        or "/" in name
        or "\\" in name
        or any(
            ord(character) < 32
            or ord(character) == 127
            for character in name
        )
    ):
        raise RestoreMountGuardError(
            "Invalid exchange name."
        )

    candidate = root / name

    mounts = read_mountpoints()

    for mount in mounts:
        if (
            mount == candidate
            or candidate in mount.parents
        ):
            raise RestoreMountGuardError(
                "Exchange contains a mounted filesystem."
            )

    try:
        info = candidate.lstat()
    except FileNotFoundError:
        info = None

    if info is not None:
        if info.st_dev != root.stat().st_dev:
            raise RestoreMountGuardError(
                "Exchange crosses a filesystem boundary."
            )

        if not (
            stat.S_ISREG(info.st_mode)
            or stat.S_ISDIR(info.st_mode)
            or stat.S_ISLNK(info.st_mode)
        ):
            raise RestoreMountGuardError(
                "Unsupported exchange entry."
            )

    if read_mountpoints() != mounts:
        raise RestoreMountGuardError(
            "Mount information changed during validation."
        )
