"""Passive QEMU smoke-test planning based on S3.

This module never executes compilers, QEMU, or target binaries.
"""

import re
import shutil
from pathlib import Path

from app.services.toolchain_manager.architecture import (
    get_target_architecture_hint,
)


_QEMU_ARCH_PATTERN = re.compile(r"[a-zA-Z0-9_+.-]+")
_MAX_TIMEOUT = 300


def plan_qemu_smoke_test(
    binary: Path,
    sysroot: Path,
    compiler_prefix: str,
    *,
    enabled: bool = False,
    timeout: int = 5,
    expected_output: str = "Server running",
    parameters: str = "",
) -> dict:
    """Prepare a read-only QEMU smoke-test diagnosis."""
    result = {
        "status": "disabled",
        "execution_allowed": False,
        "qemu_binary": None,
        "qemu_found": False,
        "target_architecture": None,
        "target_verified": False,
        "binary_found": False,
        "sysroot_found": False,
        "sysroot": None,
        "timeout": timeout,
        "expected_output": expected_output,
        "parameters": parameters,
        "reason": None,
    }

    if not isinstance(enabled, bool):
        raise ValueError("enabled muss ein boolescher Wert sein.")

    if isinstance(timeout, bool) or not isinstance(timeout, int):
        raise ValueError("QEMU-Timeout muss eine ganze Zahl sein.")

    if not 1 <= timeout <= _MAX_TIMEOUT:
        raise ValueError("QEMU-Timeout muss zwischen 1 und 300 liegen.")

    if not isinstance(expected_output, str):
        raise ValueError("Erwartete QEMU-Ausgabe muss Text sein.")

    if not isinstance(parameters, str):
        raise ValueError("QEMU-Parameter müssen Text sein.")

    if not enabled:
        result["reason"] = "qemu_test_disabled"
        return result

    binary = Path(binary)
    sysroot = Path(sysroot)

    result["binary_found"] = (
        binary.is_file() and not binary.is_symlink()
    )

    if not result["binary_found"]:
        result["status"] = "skip"
        result["reason"] = "binary_missing"
        return result

    target = get_target_architecture_hint(compiler_prefix)
    architecture = target["architecture"]

    result["target_architecture"] = architecture
    result["target_verified"] = target["verified"]

    if not architecture or not _QEMU_ARCH_PATTERN.fullmatch(architecture):
        result["status"] = "skip"
        result["reason"] = "target_architecture_unknown"
        return result

    qemu_name = f"qemu-{architecture}"
    result["qemu_binary"] = qemu_name
    result["qemu_found"] = shutil.which(qemu_name) is not None

    resolved_sysroot = sysroot.resolve(strict=False)

    if resolved_sysroot.name == "usr":
        resolved_sysroot = resolved_sysroot.parent

    result["sysroot"] = str(resolved_sysroot)
    result["sysroot_found"] = resolved_sysroot.is_dir()

    if not result["sysroot_found"]:
        result["status"] = "skip"
        result["reason"] = "sysroot_missing"
    elif not result["qemu_found"]:
        result["status"] = "skip"
        result["reason"] = "qemu_not_found"
    else:
        result["status"] = "ready_for_manual_review"
        result["reason"] = "passive_checks_completed"

    return result
