"""Passive post-build QEMU diagnostics for published OSCam binaries.

No compiler, QEMU process, or target binary is executed.
"""

import re
from pathlib import Path

from app.core.config import ARTIFACT_DIR, TOOLCHAIN_DIR
from app.services.toolchain_catalog import list_toolchains
from app.services.toolchain_manager.qemu_smoke_test import (
    plan_qemu_smoke_test,
)


_TOOLCHAIN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
_BINARY_NAME = re.compile(r"oscam-[A-Za-z0-9_.+@-]{1,200}\Z")
_SYSROOT_VALUE = re.compile(r"[A-Za-z0-9_./+-]+\Z")


def plan_published_binary_qemu_test(
    toolchain_id: str,
    binary_name: str,
    *,
    enabled: bool = False,
    timeout: int = 5,
    expected_output: str = "Server running",
    parameters: str = "",
) -> dict:
    """Inspect a published binary using its catalog toolchain metadata."""
    if (
        not isinstance(toolchain_id, str)
        or not _TOOLCHAIN_ID.fullmatch(toolchain_id)
        or toolchain_id in {".", ".."}
    ):
        raise ValueError("Ungültige Toolchain-ID.")

    if (
        not isinstance(binary_name, str)
        or not _BINARY_NAME.fullmatch(binary_name)
    ):
        raise ValueError("Ungültiger OSCam-Binärdateiname.")

    item = next(
        (
            entry
            for entry in list_toolchains()
            if entry["id"] == toolchain_id
        ),
        None,
    )

    if item is None:
        raise ValueError(f"Unbekannte Toolchain: {toolchain_id}")

    sysroot_value = item["sysroot"].strip()

    if (
        not sysroot_value
        or not _SYSROOT_VALUE.fullmatch(sysroot_value)
        or Path(sysroot_value).is_absolute()
        or ".." in Path(sysroot_value).parts
    ):
        raise ValueError("Ungültiger Sysroot-Pfad in der Toolchain.")

    root = TOOLCHAIN_DIR / toolchain_id
    sysroot = root / sysroot_value
    binary = ARTIFACT_DIR / binary_name

    result = plan_qemu_smoke_test(
        binary,
        sysroot,
        item["compiler"],
        enabled=enabled,
        timeout=timeout,
        expected_output=expected_output,
        parameters=parameters,
    )

    result["toolchain_id"] = toolchain_id
    result["binary_name"] = binary_name

    return result
