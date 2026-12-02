"""ELF format and symlink safety tests for OESDK inspection."""

import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from app.services.toolchain_manager.oesdk_relocation import (
    _elf_interpreter,
    inspect_oesdk_relocation,
)


def _make_elf32(interpreter: str, endian: str) -> bytes:
    encoded = interpreter.encode() + b"\x00"
    header = bytearray(52)
    header[:4] = b"\x7fELF"
    header[4] = 1
    header[5] = 1 if endian == "<" else 2

    struct.pack_into(endian + "I", header, 28, 52)
    struct.pack_into(endian + "H", header, 42, 32)
    struct.pack_into(endian + "H", header, 44, 1)

    program = struct.pack(
        endian + "IIIIIIII",
        3, 84, 0, 0, len(encoded), len(encoded), 4, 1,
    )
    return bytes(header) + program + encoded


@pytest.mark.parametrize("endian", ["<", ">"])
def test_elf32_interpreter(endian):
    with TemporaryDirectory() as directory:
        path = Path(directory) / "gcc"
        interpreter = "/old/sdk/sysroots/native/lib/ld.so"
        path.write_bytes(_make_elf32(interpreter, endian))
        assert _elf_interpreter(path) == interpreter


@pytest.mark.parametrize(
    "data",
    [
        b"not an ELF",
        b"\x7fELF",
        b"\x7fELF" + b"\x00" * 100,
    ],
)
def test_invalid_elf_returns_none(data):
    with TemporaryDirectory() as directory:
        path = Path(directory) / "gcc"
        path.write_bytes(data)
        assert _elf_interpreter(path) is None


def test_relative_interpreter_rejected():
    with TemporaryDirectory() as directory:
        path = Path(directory) / "gcc"
        path.write_bytes(_make_elf32("relative/ld.so", "<"))
        assert _elf_interpreter(path) is None


def test_symlinked_toolchain_rejected():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        real = root / "real"
        real.mkdir()
        link = root / "linked"
        link.symlink_to(real, target_is_directory=True)

        result = inspect_oesdk_relocation(link)
        assert result["status"] == "not_applicable"
        assert result["reason"] == "missing_or_symlinked_toolchain"


def test_inspection_never_executes_sdk_script():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        native_bin = (
            root / "sysroots" / "x86_64-oesdk-linux" / "usr" / "bin"
        )
        native_bin.mkdir(parents=True)

        (root / "relocate_sdk.py").write_text(
            "raise RuntimeError('MUST NOT EXECUTE')\n",
            encoding="utf-8",
        )

        with patch(
            "subprocess.run",
            side_effect=AssertionError("Execution forbidden"),
        ):
            result = inspect_oesdk_relocation(root)

        assert result["status"] == "inspection_incomplete"
