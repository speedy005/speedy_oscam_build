"""Safe removal of catalog-registered toolchain installations."""

import re
import shutil
from app.services.toolchain_manager.operation_scope import toolchain_operation
from pathlib import Path

from app.core.config import TOOLCHAIN_DIR
from app.services.toolchain_catalog import list_toolchains


_TOOLCHAIN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}$")


def remove_toolchain(toolchain_id: str, *, confirmed: bool = False) -> dict:
    """Remove one installed toolchain only after explicit confirmation."""

    if not confirmed:
        raise ValueError("Die Entfernung muss ausdrücklich bestätigt werden.")

    if (
        not isinstance(toolchain_id, str)
        or not _TOOLCHAIN_ID_PATTERN.fullmatch(toolchain_id)
        or toolchain_id in (".", "..")
    ):
        raise ValueError("Ungültige Toolchain-ID.")

    if toolchain_id == "native":
        raise ValueError("Die native Toolchain darf nicht entfernt werden.")

    catalog = list_toolchains()
    if not any(item["id"] == toolchain_id for item in catalog):
        raise ValueError(f"Unbekannte Toolchain: {toolchain_id}")

    root = Path(TOOLCHAIN_DIR)

    if root.is_symlink():
        raise ValueError("Das Toolchain-Stammverzeichnis darf kein Symlink sein.")

    if not root.is_dir():
        return {
            "toolchain_id": toolchain_id,
            "removed": False,
            "reason": "not_installed",
        }

    with toolchain_operation(root):
        target = root / toolchain_id

        if target.is_symlink():
            raise ValueError("Das Toolchain-Ziel darf kein Symlink sein.")

        if not target.exists():
            return {
                "toolchain_id": toolchain_id,
                "removed": False,
                "reason": "not_installed",
            }

        if not target.is_dir():
            raise ValueError("Das Toolchain-Ziel ist kein Verzeichnis.")

        resolved_root = root.resolve(strict=True)
        resolved_target = target.resolve(strict=True)

        if resolved_target.parent != resolved_root:
            raise ValueError("Das Toolchain-Ziel liegt außerhalb des Stammverzeichnisses.")

        shutil.rmtree(target)

        return {
            "toolchain_id": toolchain_id,
            "removed": True,
        }
