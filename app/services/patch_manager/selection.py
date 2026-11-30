"""Ordered local patch selection with checksum validation."""

from pathlib import Path
import re

from .catalog import inspect_local_patch
from .download_config import _validate_name


MAX_SELECTED_PATCHES = 100


class PatchSelectionError(ValueError):
    """Invalid ordered patch selection."""


def prepare_patch_selection(
    patch_dir: Path,
    selected: list,
) -> dict:
    """Validate selected patches without executing them."""

    if (
        not isinstance(selected, list)
        or not selected
        or len(selected) > MAX_SELECTED_PATCHES
    ):
        raise PatchSelectionError(
            "Invalid patch selection count."
        )

    names = set()
    requested = []

    for item in selected:
        if (
            not isinstance(item, dict)
            or set(item) != {"name", "sha256"}
        ):
            raise PatchSelectionError(
                "Invalid patch selection entry."
            )

        name = item["name"]
        checksum = item["sha256"]

        if not isinstance(name, str):
            raise PatchSelectionError(
                "Invalid patch filename."
            )

        _validate_name(name)

        if (
            not isinstance(checksum, str)
            or re.fullmatch(
                r"[0-9a-f]{64}", checksum
            ) is None
        ):
            raise PatchSelectionError(
                "Invalid patch checksum."
            )

        key = name.casefold()

        if key in names:
            raise PatchSelectionError(
                "Duplicate selected patch."
            )

        names.add(key)
        requested.append((name, checksum))

    root = Path(patch_dir)

    if root.is_symlink() or not root.is_dir():
        raise PatchSelectionError(
            "Invalid patch directory."
        )

    entries = []

    for position, (name, checksum) in enumerate(
        requested, 1
    ):
        patch = inspect_local_patch(root, name)

        if not patch["valid"]:
            raise PatchSelectionError(
                "Invalid selected patch: " + name
            )

        if patch["sha256"] != checksum:
            raise PatchSelectionError(
                "Patch checksum changed: " + name
            )

        entries.append({
            "position": position,
            **patch,
        })

    return {
        "successful": True,
        "count": len(entries),
        "total_size_bytes": sum(
            entry["size_bytes"]
            for entry in entries
        ),
        "total_hunks": sum(
            entry["hunk_count"]
            for entry in entries
        ),
        "patches": entries,
        "executed": False,
    }
