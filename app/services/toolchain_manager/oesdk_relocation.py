"""Read-only inspection of OpenEmbedded SDK relocation requirements.

Based on S3 support/functions/_toolchain::_oesdk_relocate.
Never executes relocate_sdk.py or modifies SDK files.
"""

import os
import struct
from pathlib import Path


def _elf_interpreter(path: Path) -> str | None:
    """Read PT_INTERP from a regular ELF file without executing it."""
    try:
        if path.is_symlink() or not path.is_file():
            return None

        with path.open("rb") as stream:
            header = stream.read(64)

            if len(header) < 52 or header[:4] != bytes.fromhex("7f454c46"):
                return None

            elf_class = header[4]
            endian = {1: "<", 2: ">"}.get(header[5])

            if elf_class not in (1, 2) or endian is None:
                return None

            if elf_class == 2:
                if len(header) < 64:
                    return None
                phoff = struct.unpack_from(endian + "Q", header, 32)[0]
                phentsize = struct.unpack_from(endian + "H", header, 54)[0]
                phnum = struct.unpack_from(endian + "H", header, 56)[0]
                entry_format = endian + "IIQQQQQQ"
                min_size = 56
            else:
                phoff = struct.unpack_from(endian + "I", header, 28)[0]
                phentsize = struct.unpack_from(endian + "H", header, 42)[0]
                phnum = struct.unpack_from(endian + "H", header, 44)[0]
                entry_format = endian + "IIIIIIII"
                min_size = 32

            if phentsize < min_size or phnum > 4096:
                return None

            file_size = path.stat().st_size
            if phoff > file_size or phnum * phentsize > file_size - phoff:
                return None

            for index in range(phnum):
                stream.seek(phoff + index * phentsize)
                entry = stream.read(min_size)
                if len(entry) != min_size:
                    return None

                fields = struct.unpack(entry_format, entry)
                if fields[0] != 3:
                    continue

                offset = fields[2] if elf_class == 2 else fields[1]
                size = fields[5] if elf_class == 2 else fields[4]

                if not 1 <= size <= 4096 or offset > file_size - size:
                    return None

                stream.seek(offset)
                raw = stream.read(size).split(b"\0", 1)[0]
                interpreter = os.fsdecode(raw)

                return interpreter if interpreter.startswith("/") else None

    except (OSError, ValueError, struct.error):
        return None

    return None


def inspect_oesdk_relocation(toolchain_dir: Path) -> dict:
    """Inspect an OESDK installation without changing any files."""
    result = {
        "status": "not_applicable",
        "relocation_required": None,
        "interpreter": None,
        "old_prefix": None,
        "relocate_script_found": False,
        "sdk_loader_found": False,
        "reason": None,
    }

    root = Path(toolchain_dir)

    if root.is_symlink() or not root.is_dir():
        result["reason"] = "missing_or_symlinked_toolchain"
        return result

    native = root / "sysroots" / "x86_64-oesdk-linux"

    if native.is_symlink() or not native.is_dir():
        result["reason"] = "not_an_oesdk_layout"
        return result

    result["status"] = "inspection_incomplete"

    bin_dir = native / "usr" / "bin"

    if bin_dir.is_symlink() or not bin_dir.is_dir():
        result["reason"] = "missing_native_bin"
        return result

    interpreter = None

    for directory, dirs, files in os.walk(bin_dir, followlinks=False):
        dirs[:] = sorted(
            name for name in dirs
            if not (Path(directory) / name).is_symlink()
        )

        for name in sorted(files):
            if not name.endswith("-gcc") or "++" in name:
                continue

            interpreter = _elf_interpreter(Path(directory) / name)
            if interpreter:
                break

        if interpreter:
            break

    if not interpreter:
        result["reason"] = "no_gcc_elf_interpreter"
        return result

    result["interpreter"] = interpreter

    if Path(interpreter).is_file():
        result["status"] = "not_required"
        result["relocation_required"] = False
        result["reason"] = "original_interpreter_exists"
        return result

    old_prefix = interpreter.split("/sysroots/", 1)

    if len(old_prefix) != 2 or not old_prefix[0]:
        result["reason"] = "cannot_derive_old_prefix"
        return result

    result["old_prefix"] = old_prefix[0]

    script = root / "relocate_sdk.py"
    loader = native / "lib" / Path(interpreter).name

    result["relocate_script_found"] = (
        script.is_file() and not script.is_symlink()
    )
    result["sdk_loader_found"] = (
        loader.is_file() and not loader.is_symlink()
    )

    if not result["relocate_script_found"]:
        result["reason"] = "missing_relocation_script"
    elif not result["sdk_loader_found"]:
        result["reason"] = "missing_sdk_loader"
    else:
        result["status"] = "relocation_candidate"
        result["relocation_required"] = True
        result["reason"] = "old_interpreter_missing"

    return result
