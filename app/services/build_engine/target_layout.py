"""Shared target layout discovery without compiler execution."""

from pathlib import Path
from types import SimpleNamespace
import os
import re

from app.core import config
from app.services.library_manager.sysroot import (
    discover_sysroot,
)
from app.services.library_manager.safe_files import (
    open_root,
)


def discover_native_sysroot():
    """Require an explicitly configured native target root."""
    configured = (
        config.NATIVE_LIBRARY_SYSROOT
    )

    if (
        not isinstance(configured, str)
        or not configured.strip()
    ):
        raise ValueError(
            "Native runtime library resolution "
            "requires a dedicated target layout."
        )

    native_root = Path(configured)

    if not native_root.is_absolute():
        raise ValueError(
            "Native sysroot must be absolute."
        )

    fd = open_root(native_root)
    os.close(fd)

    native_root = native_root.resolve(
        strict=True
    )

    forbidden = (
        Path("/"),
        Path("/usr"),
        Path("/lib"),
        Path("/lib64"),
        Path("/etc"),
        Path("/proc"),
        Path("/sys"),
        Path("/dev"),
        Path("/run"),
    )

    if any(
        native_root == item
        or (
            item != Path("/")
            and item in native_root.parents
        )
        for item in forbidden
    ):
        raise ValueError(
            "Host system sysroot is forbidden."
        )

    return discover_sysroot(
        native_root.parent,
        configured_sysroot=native_root.name,
    )



def multiarch_directories(sysroot, elf):
    """Select target-specific GNU multiarch directories."""

    machine = elf.machine
    bits = elf.bits
    endian = elf.endian
    flags = elf.flags

    triplets = ()

    if machine == 40 and bits == 32:
        hardfloat = bool(flags & 0x400)
        softfloat = bool(flags & 0x200)

        if hardfloat != softfloat:
            prefix = (
                "armeb" if endian == "big"
                else "arm"
            )

            suffix = (
                "gnueabihf" if hardfloat
                else "gnueabi"
            )

            triplets = (
                f"{prefix}-linux-{suffix}",
            )

    elif machine == 183 and bits == 64:
        prefix = (
            "aarch64_be" if endian == "big"
            else "aarch64"
        )

        triplets = (
            f"{prefix}-linux-gnu",
        )

    elif machine == 8 and bits == 32:
        prefix = (
            "mipsel" if endian == "little"
            else "mips"
        )

        triplets = (
            f"{prefix}-linux-gnu",
        )

    elif machine == 20 and bits == 32:
        if endian == "big":
            triplets = (
                "powerpc-linux-gnu",
            )

    elif machine == 21 and bits == 64:
        prefix = (
            "powerpc64le" if endian == "little"
            else "powerpc64"
        )

        triplets = (
            f"{prefix}-linux-gnu",
        )

    elif machine == 42 and bits == 32:
        if endian == "little":
            triplets = ("sh4-linux-gnu",)

    elif machine == 3 and bits == 32:
        if endian == "little":
            triplets = ("i386-linux-gnu",)

    elif machine == 62 and bits == 64:
        if endian == "little":
            triplets = ("x86_64-linux-gnu",)

    elif machine == 243 and bits == 64:
        if endian == "little":
            triplets = ("riscv64-linux-gnu",)

    libraries = []
    pkgconfig = []
    includes = []

    def add_directory(collection, relative):
        candidate = sysroot / relative

        try:
            fd = open_root(candidate)
        except (OSError, ValueError):
            return

        os.close(fd)
        collection.append(relative)

    for triplet in triplets:
        for prefix in ("lib", "usr/lib"):
            relative = f"{prefix}/{triplet}"

            add_directory(
                libraries,
                relative,
            )

            add_directory(
                pkgconfig,
                f"{relative}/pkgconfig",
            )

        for prefix in ("include", "usr/include"):
            add_directory(
                includes,
                f"{prefix}/{triplet}",
            )

    return (
        tuple(libraries),
        tuple(pkgconfig),
        tuple(includes),
    )


def configured_target(command):
    """Infer a supported target from a GNU compiler prefix."""

    prefixes = [
        item[6:]
        for item in command
        if isinstance(item, str)
        and item.startswith("CROSS=")
    ]

    if len(prefixes) != 1:
        return None

    prefix = prefixes[0]

    match = re.fullmatch(
        r"([A-Za-z0-9_]+)"
        r"(?:-[A-Za-z0-9_.]+)*"
        r"-linux-(gnu|gnueabi|gnueabihf)-",
        prefix,
    )

    if match is None:
        return None

    arch, abi = match.groups()

    targets = {
        "aarch64": (183, 64, "little"),
        "aarch64_be": (183, 64, "big"),
        "mips": (8, 32, "big"),
        "mipsel": (8, 32, "little"),
        "powerpc": (20, 32, "big"),
        "powerpc64": (21, 64, "big"),
        "powerpc64le": (21, 64, "little"),
        "sh4": (42, 32, "little"),
        "x86_64": (62, 64, "little"),
        "riscv64": (243, 64, "little"),
    }

    flags = 0

    if re.fullmatch(
        r"arm(?:eb|v[4-8][a-z0-9_]*)?",
        arch,
    ):
        if abi not in ("gnueabi", "gnueabihf"):
            return None

        machine, bits, endian = (
            40,
            32,
            "big" if arch == "armeb" else "little",
        )

        flags = (
            0x400 if abi == "gnueabihf"
            else 0x200
        )

    elif abi != "gnu":
        return None

    elif re.fullmatch(r"i[3-6]86", arch):
        machine, bits, endian = (
            3, 32, "little"
        )

    elif arch in targets:
        machine, bits, endian = targets[arch]

    else:
        return None

    return SimpleNamespace(
        machine=machine,
        bits=bits,
        endian=endian,
        flags=flags,
    )


def prebuild_layout_options(toolchain_id, command):
    """Collect configured target metadata paths."""

    if toolchain_id == "native":
        configured = config.NATIVE_LIBRARY_SYSROOT

        if isinstance(configured, str) and not configured.strip():
            return {}

        layout = discover_native_sysroot()

    else:
        if (
            not isinstance(toolchain_id, str)
            or re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",
                toolchain_id,
            ) is None
            or ".." in toolchain_id
        ):
            raise ValueError("Invalid toolchain ID.")

        layout = discover_sysroot(
            config.TOOLCHAIN_DIR / toolchain_id
        )

    def relative(paths):
        return tuple(
            path.relative_to(
                layout.sysroot
            ).as_posix()
            for path in paths
        )

    pc = relative(layout.pkgconfig_dirs)
    inc = relative(layout.include_dirs)

    target = configured_target(command)

    if target is not None:
        _, multi_pc, multi_inc = multiarch_directories(
            layout.sysroot,
            target,
        )

        pc += multi_pc
        inc += multi_inc

    return {
        "sysroot": layout.sysroot,
        "pkgconfig_dirs": tuple(dict.fromkeys(pc)),
        "include_dirs": tuple(dict.fromkeys(inc)),
    }
