"""Passive compiler architecture inspection inspired by S3.

No compiler or toolchain executable is launched.
"""

import platform
import struct
from pathlib import Path


_ELF_MACHINES = {
    3: "i386",
    8: "mips",
    20: "powerpc",
    21: "powerpc64",
    40: "arm",
    62: "x86_64",
    183: "aarch64",
    243: "riscv",
}


def get_build_architecture() -> dict:
    """Architecture of the system running Speedy."""
    return {
        "architecture": platform.machine() or None,
        "source": "platform.machine",
        "verified": True,
    }


def get_host_architecture(binary: Path) -> dict:
    """Read an ELF tool's machine type without executing it."""
    result = {
        "architecture": None,
        "source": "elf_header",
        "verified": False,
    }

    try:
        if binary.is_symlink() or not binary.is_file():
            return result

        with binary.open("rb") as stream:
            header = stream.read(20)

        if len(header) < 20 or header[:4] != b"\x7fELF":
            return result

        endian = {1: "<", 2: ">"}.get(header[5])
        if endian is None or header[4] not in (1, 2):
            return result

        machine = struct.unpack(endian + "H", header[18:20])[0]
        architecture = _ELF_MACHINES.get(machine)

        if architecture:
            result["architecture"] = architecture
            result["verified"] = True

    except OSError:
        pass

    return result


def get_target_architecture_hint(compiler_prefix: str) -> dict:
    """Infer a target hint from the compiler prefix, not the compiler."""
    result = {
        "architecture": None,
        "source": "compiler_prefix",
        "verified": False,
    }

    if not isinstance(compiler_prefix, str):
        return result

    prefix = compiler_prefix.strip()

    if not prefix or not prefix.endswith("-"):
        return result

    architecture = prefix.split("-", 1)[0]

    if architecture and architecture.isascii() and all(
        char.isalnum() or char in "_+." for char in architecture
    ):
        result["architecture"] = architecture.lower()

    return result
