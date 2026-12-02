"""Tests for read-only OpenEmbedded SDK relocation inspection."""

import struct
from pathlib import Path
from tempfile import TemporaryDirectory

from app.services.toolchain_manager.oesdk_relocation import (
    _elf_interpreter,
    inspect_oesdk_relocation,
)


def _make_elf64(interpreter: str) -> bytes:
    encoded = interpreter.encode("utf-8") + b"\x00"
    header = bytearray(64)
    header[:4] = b"\x7fELF"
    header[4] = 2
    header[5] = 1

    struct.pack_into("<Q", header, 32, 64)
    struct.pack_into("<H", header, 54, 56)
    struct.pack_into("<H", header, 56, 1)

    program = struct.pack(
        "<IIQQQQQQ",
        3, 4, 120, 0, 0, len(encoded), len(encoded), 1,
    )

    return bytes(header) + program + encoded


def _make_oesdk(root: Path, interpreter: str) -> Path:
    native = root / "sysroots" / "x86_64-oesdk-linux"
    bin_dir = native / "usr" / "bin"
    bin_dir.mkdir(parents=True)

    gcc = bin_dir / "arm-linux-gcc"
    gcc.write_bytes(_make_elf64(interpreter))
    return native


def test_missing_layout():
    with TemporaryDirectory() as directory:
        result = inspect_oesdk_relocation(Path(directory))
    assert result["status"] == "not_applicable"


def test_missing_gcc():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "sysroots" / "x86_64-oesdk-linux" / "usr" / "bin").mkdir(
            parents=True
        )
        result = inspect_oesdk_relocation(root)

    assert result["status"] == "inspection_incomplete"
    assert result["reason"] == "no_gcc_elf_interpreter"


def test_elf64_interpreter():
    with TemporaryDirectory() as directory:
        binary = Path(directory) / "gcc"
        interpreter = "/old/sdk/sysroots/x86_64-oesdk-linux/lib/ld-linux.so.2"
        binary.write_bytes(_make_elf64(interpreter))
        assert _elf_interpreter(binary) == interpreter


def test_missing_relocation_script():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        interpreter = "/old/sdk/sysroots/x86_64-oesdk-linux/lib/ld-linux.so.2"
        _make_oesdk(root, interpreter)

        result = inspect_oesdk_relocation(root)

    assert result["status"] == "inspection_incomplete"
    assert result["old_prefix"] == "/old/sdk"
    assert result["reason"] == "missing_relocation_script"


def test_relocation_candidate():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        interpreter = "/old/sdk/sysroots/x86_64-oesdk-linux/lib/ld-linux.so.2"
        native = _make_oesdk(root, interpreter)

        (root / "relocate_sdk.py").write_text(
            "# mock relocation script\n",
            encoding="utf-8",
        )

        loader = native / "lib" / "ld-linux.so.2"
        loader.parent.mkdir(parents=True)
        loader.write_bytes(b"mock loader")

        result = inspect_oesdk_relocation(root)

    assert result["status"] == "relocation_candidate"
    assert result["relocation_required"] is True
    assert result["relocate_script_found"] is True
    assert result["sdk_loader_found"] is True
