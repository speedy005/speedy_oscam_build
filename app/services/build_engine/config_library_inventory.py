"""Read-only library candidate inspection for Configuration Studio."""

from app.services.library_manager.catalog import (
    identify_linker_library,
)
from app.services.library_manager.safe_files import (
    read_target_file,
    open_root,
)
from app.services.library_manager.elf_info import (
    parse_elf_header,
)
from app.services.build_info.prebuild_libraries import (
    collect_prebuild_libraries,
)

import os
import re


DEFAULT_LIBRARY_DIRS = (
    "usr/lib",
    "lib",
    "usr/lib64",
    "lib64",
    "usr/lib32",
    "lib32",
)


def inspect_library_file(sysroot, relative, target):
    try:
        snapshot = read_target_file(
            sysroot,
            relative,
            max_bytes=32 * 1024**2,
        )
    except FileNotFoundError:
        return None
    except (ValueError, OSError) as exc:
        return {
            "path": relative,
            "status": "review_required",
            "reason": str(exc)[:512],
        }

    result = {
        "path": relative,
        "real_path": snapshot.real_path,
        "size_bytes": snapshot.size_bytes,
        "sha256": snapshot.sha256,
        "architecture": None,
        "status": "review_required",
        "abi_verified": False,
    }

    if relative.endswith(".a"):
        result["kind"] = "static"

        if snapshot.data.startswith(b"!<arch>\n"):
            result["reason"] = (
                "Archive members not yet inspected."
            )
        else:
            result["reason"] = (
                "Unsupported or invalid static archive."
            )

        return result

    result["kind"] = "shared"

    try:
        elf = parse_elf_header(snapshot.data)
    except ValueError:
        result["reason"] = (
            "Not a supported ELF header; "
            "possibly a linker script."
        )
        return result

    result["architecture"] = elf.to_dict()

    if elf.file_type != "shared_object":
        result["reason"] = "Not an ELF shared object."
        return result

    if target is None:
        result["reason"] = "Target architecture unknown."
        return result

    if any(
        getattr(elf, key) != target[key]
        for key in ("machine", "bits", "endian")
    ):
        result["status"] = "architecture_mismatch"
        result["reason"] = "Target architecture mismatch."
        return result

    if elf.machine == 40:
        actual = elf.flags & 0x600
        expected = target["flags"] & 0x600

        if actual in (0x200, 0x400) and expected in (
            0x200, 0x400
        ):
            if actual != expected:
                result["status"] = "architecture_mismatch"
                result["reason"] = "ARM float ABI mismatch."
                return result

    result["status"] = "detected"
    result["reason"] = (
        "Basic ELF architecture matches inferred target."
    )

    return result


def inspect_header(sysroot, relative):
    try:
        snapshot = read_target_file(
            sysroot,
            relative,
            max_bytes=4 * 1024**2,
        )
    except FileNotFoundError:
        return None
    except (ValueError, OSError) as exc:
        return {
            "path": relative,
            "status": "review_required",
            "reason": str(exc)[:512],
        }

    return {
        "path": relative,
        "status": "detected",
        "sha256": snapshot.sha256,
    }


def validate_directories(directories):
    if not isinstance(directories, (list, tuple)):
        raise ValueError("Invalid search directories.")

    if len(directories) > 32:
        raise ValueError("Too many search directories.")

    for directory in directories:
        if (
            not isinstance(directory, str)
            or not re.fullmatch(
                r"[A-Za-z0-9_+./-]{1,4096}",
                directory,
            )
            or any(
                part in ("", ".", "..")
                for part in directory.split("/")
            )
        ):
            raise ValueError("Unsafe search directory.")

    return tuple(dict.fromkeys(directories))


def inspect_required_libraries(
    sysroot,
    required,
    *,
    target=None,
    library_dirs=DEFAULT_LIBRARY_DIRS,
    include_dirs=("usr/include", "include"),
    pkgconfig_dirs=(
        "usr/lib/pkgconfig",
        "lib/pkgconfig",
        "usr/share/pkgconfig",
    ),
):
    if not isinstance(required, (list, tuple)):
        raise ValueError("Invalid library list.")

    if len(required) > 32:
        raise ValueError("Too many required libraries.")

    for name in required:
        if (
            not isinstance(name, str)
            or not re.fullmatch(
                r"lib[A-Za-z0-9_+.-]{1,100}",
                name,
            )
        ):
            raise ValueError("Invalid library name.")

    library_dirs = validate_directories(library_dirs)
    include_dirs = validate_directories(include_dirs)
    pkgconfig_dirs = validate_directories(pkgconfig_dirs)

    fd = open_root(sysroot)
    os.close(fd)

    if required:
        metadata = collect_prebuild_libraries(
            sysroot,
            include_dirs=include_dirs,
            pkgconfig_dirs=pkgconfig_dirs,
        )
    else:
        metadata = {"records": []}

    versions = {
        item["family"]: item
        for item in metadata["records"]
    }

    records = []

    for name in sorted(set(required)):
        definition = identify_linker_library(name[3:])

        files = []
        headers = []

        for directory in library_dirs:
            for suffix in (".so", ".a"):
                relative = directory + "/" + name + suffix

                item = inspect_library_file(
                    sysroot,
                    relative,
                    target,
                )

                if item is not None:
                    files.append(item)

        if definition is not None:
            for directory in include_dirs:
                for header in definition.header_paths:
                    item = inspect_header(
                        sysroot,
                        directory + "/" + header,
                    )

                    if item is not None:
                        headers.append(item)

        states = {item["status"] for item in files}

        if "detected" in states:
            status = "detected"
        elif "review_required" in states:
            status = "review_required"
        elif "architecture_mismatch" in states:
            status = "architecture_mismatch"
        else:
            status = "not_found"

        family = (
            definition.library_id
            if definition is not None
            else None
        )

        records.append({
            "name": name,
            "family": family,
            "status": status,
            "files": files,
            "headers": headers,
            "version_metadata": versions.get(family),
            "link_verified": False,
        })

    return {
        "status": "inspected",
        "scope": "target_sysroot_linker_candidates",
        "records": records,
        "library_dirs": list(library_dirs),
        "include_dirs": list(include_dirs),
        "pkgconfig_dirs": list(pkgconfig_dirs),
        "host_fallback": False,
        "compiler_executed": False,
        "link_verified": False,
        "abi_verified": False,
        "library_availability_verified": False,
    }
