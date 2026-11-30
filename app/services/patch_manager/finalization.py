"""Finalize patch metadata inside a staged workspace."""

from dataclasses import dataclass
from pathlib import Path
import os
import stat

from .marker import (
    AppliedPatch,
    PatchMarker,
    mark_patched,
    read_patch_marker,
)

from .webif import prepare_webif_patch

from .transaction import (
    PatchTransactionError,
    validate_staged_workspace,
)


MAX_SOURCE_BYTES = 16 * 1024 * 1024


class PatchFinalizationError(PatchTransactionError):
    """Patch finalization failed."""


@dataclass(frozen=True)
class PatchFinalizationResult:
    marker: PatchMarker
    webif_enabled: bool
    webif_changed: bool


def _read_source(path: Path) -> bytes:
    try:
        fd = os.open(
            path,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > MAX_SOURCE_BYTES
            ):
                raise PatchFinalizationError(
                    "Unsafe OSCam source file."
                )

            data = stream.read(MAX_SOURCE_BYTES + 1)

            if len(data) > MAX_SOURCE_BYTES:
                raise PatchFinalizationError(
                    "OSCam source file too large."
                )

            return data

    except OSError as exc:
        raise PatchFinalizationError(
            f"Cannot read {path.name}."
        ) from exc


def _write_source(
    path: Path,
    original: bytes,
    replacement: bytes,
) -> None:

    try:
        fd = os.open(
            path,
            os.O_RDWR
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
        )

        with os.fdopen(fd, "r+b") as stream:
            info = os.fstat(stream.fileno())

            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size != len(original)
                or stream.read(
                    MAX_SOURCE_BYTES + 1
                ) != original
            ):
                raise PatchFinalizationError(
                    "OSCam source changed unexpectedly."
                )

            stream.seek(0)
            stream.write(replacement)
            stream.truncate()
            stream.flush()
            os.fsync(stream.fileno())

    except OSError as exc:
        raise PatchFinalizationError(
            f"Cannot update {path.name}."
        ) from exc


def finalize_staged_patches(
    workspace: Path,
    patches: tuple[AppliedPatch, ...],
    *,
    webif: bool = False,
) -> PatchFinalizationResult:
    """Finalize a disposable staged workspace.

    The caller must discard the entire staged workspace
    if this operation raises an exception.
    """

    if type(webif) is not bool:
        raise PatchFinalizationError(
            "Invalid WebIf option."
        )

    root = Path(workspace)

    validate_staged_workspace(root)

    if read_patch_marker(root) is not None:
        raise PatchFinalizationError(
            "Workspace is already patched."
        )

    marker = PatchMarker(tuple(patches))

    changed = False

    if webif:
        config_path = root / "config.h"
        oscam_path = root / "oscam.c"

        config_data = _read_source(config_path)
        oscam_data = _read_source(oscam_path)

        result = prepare_webif_patch(
            config_data,
            oscam_data,
            marker,
        )

        if result.changed:
            _write_source(
                config_path,
                config_data,
                result.config_data,
            )

            _write_source(
                oscam_path,
                oscam_data,
                result.oscam_data,
            )

            changed = True

    mark_patched(root, marker.patches)

    validate_staged_workspace(root)

    return PatchFinalizationResult(
        marker=marker,
        webif_enabled=webif,
        webif_changed=changed,
    )
