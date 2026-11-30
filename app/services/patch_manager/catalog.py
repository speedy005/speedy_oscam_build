"""Independent local patch catalog."""

from pathlib import Path
import hashlib

from .service import (
    PatchManagerError,
    _read_patch_bytes,
    _validate_git_modes,
)
from .download_config import _validate_name
from .parser import parse_patch_structure
from .binary import validate_binary_sections


def inspect_local_patch(patch_dir: Path, name: str) -> dict:
    """Inspect a local patch without executing it."""

    _validate_name(name)

    root = Path(patch_dir)
    data = _read_patch_bytes(root / name)

    result = {
        "name": name,
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "binary": b"GIT binary patch" in data,
        "valid": False,
        "placeholder": not data and name == "no.patch",
        "hunk_count": 0,
        "binary_section_count": 0,
        "normalization_count": 0,
        "error": None,
    }

    if result["placeholder"]:
        return result

    try:
        structure = parse_patch_structure(data)

        _validate_git_modes(structure.metadata_lines)

        sections = validate_binary_sections(
            structure.metadata_lines
        )

        if not structure.hunk_count and not sections:
            raise PatchManagerError(
                "No supported patch content."
            )

        result.update(
            valid=True,
            hunk_count=structure.hunk_count,
            binary_section_count=len(sections),
            normalization_count=len(
                structure.normalized_lines
            ),
        )

    except (ValueError, PatchManagerError) as exc:
        result["error"] = str(exc)[:2048]

    return result


def list_local_patches(patch_dir: Path) -> dict:
    """List local patches in deterministic order."""

    root = Path(patch_dir)

    if root.is_symlink() or not root.is_dir():
        raise PatchManagerError(
            "Invalid patch directory."
        )

    entries = []

    for path in sorted(
        root.glob("*.patch"),
        key=lambda item: item.name,
    ):
        try:
            entry = inspect_local_patch(
                root, path.name
            )

        except (ValueError, OSError, PatchManagerError) as exc:
            entry = {
                "name": path.name,
                "valid": False,
                "placeholder": False,
                "error": str(exc)[:2048],
            }

        entries.append(entry)

    return {
        "total": len(entries),
        "valid": sum(
            entry["valid"] for entry in entries
        ),
        "invalid": sum(
            not entry["valid"]
            and not entry["placeholder"]
            for entry in entries
        ),
        "placeholders": sum(
            entry["placeholder"] for entry in entries
        ),
        "patches": entries,
    }
