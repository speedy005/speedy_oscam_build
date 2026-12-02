"""S3-compatible patch state tracking."""

from dataclasses import dataclass, asdict
from pathlib import Path
import json
import os
import re
import stat

from .transaction import (
    PatchTransactionError,
    validate_staged_workspace,
)


MARKER_NAME = ".speedy-patched.json"
MAX_MARKER_BYTES = 1024 * 1024
MARKER_VERSION = 1


class PatchMarkerError(PatchTransactionError):
    """Invalid or conflicting patch marker."""


@dataclass(frozen=True)
class AppliedPatch:
    name: str
    sha256: str

    def __post_init__(self):
        if (
            not isinstance(self.name, str)
            or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._-]{0,249}\.patch",
                self.name,
            )
            or ".." in self.name
        ):
            raise PatchMarkerError(
                "Invalid patch name."
            )

        if (
            not isinstance(self.sha256, str)
            or not re.fullmatch(
                r"[0-9a-f]{64}", self.sha256
            )
        ):
            raise PatchMarkerError(
                "Invalid patch checksum."
            )


@dataclass(frozen=True)
class PatchMarker:
    patches: tuple[AppliedPatch, ...]

    def __post_init__(self):
        if not self.patches:
            raise PatchMarkerError(
                "Empty patch marker."
            )

        names = [
            patch.name.casefold()
            for patch in self.patches
        ]

        if len(names) != len(set(names)):
            raise PatchMarkerError(
                "Duplicate patch name."
            )

    def to_dict(self):
        return {
            "version": MARKER_VERSION,
            "patches": [
                asdict(patch)
                for patch in self.patches
            ],
        }

    def nitro_text(self):
        return r"\n\t\t".join(
            patch.name for patch in self.patches
        )


def read_patch_marker(
    workspace: Path,
) -> PatchMarker | None:

    root = Path(workspace)
    validate_staged_workspace(root)

    target = root / MARKER_NAME

    try:
        fd = os.open(
            target,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

    except FileNotFoundError:
        return None

    except OSError as exc:
        raise PatchMarkerError(
            "Cannot open patch marker."
        ) from exc

    try:
        info = os.fstat(fd)

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > MAX_MARKER_BYTES
        ):
            raise PatchMarkerError(
                "Unsafe patch marker."
            )

        with os.fdopen(os.dup(fd), "rb") as stream:
            data = stream.read(
                MAX_MARKER_BYTES + 1
            )

        if len(data) > MAX_MARKER_BYTES:
            raise PatchMarkerError(
                "Patch marker too large."
            )

    finally:
        os.close(fd)

    try:
        payload = json.loads(
            data.decode("utf-8")
        )

        if (
            not isinstance(payload, dict)
            or set(payload) != {"version", "patches"}
            or type(payload["version"]) is not int
            or payload["version"] != MARKER_VERSION
            or not isinstance(payload["patches"], list)
        ):
            raise PatchMarkerError(
                "Unsupported patch marker format."
            )

        return PatchMarker(
            patches=tuple(
                AppliedPatch(**entry)
                for entry in payload["patches"]
            )
        )

    except (
        ValueError,
        TypeError,
        UnicodeError,
        KeyError,
    ) as exc:
        raise PatchMarkerError(
            "Invalid patch marker."
        ) from exc


def is_patched(workspace: Path) -> bool:
    return read_patch_marker(workspace) is not None


def mark_patched(
    workspace: Path,
    patches: tuple[AppliedPatch, ...],
) -> PatchMarker:

    root = Path(workspace)
    validate_staged_workspace(root)

    marker = PatchMarker(
        patches=tuple(patches)
    )

    data = (
        json.dumps(
            marker.to_dict(),
            indent=2,
            ensure_ascii=True,
        ) + "\n"
    ).encode("utf-8")

    if len(data) > MAX_MARKER_BYTES:
        raise PatchMarkerError(
            "Patch marker too large."
        )

    target = root / MARKER_NAME

    try:
        fd = os.open(
            target,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
        )

    except OSError as exc:
        raise PatchMarkerError(
            "Cannot create patch marker."
        ) from exc

    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    except OSError as exc:
        target.unlink(missing_ok=True)

        raise PatchMarkerError(
            "Cannot write patch marker."
        ) from exc

    return marker
