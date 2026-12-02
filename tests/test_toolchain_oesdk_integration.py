"""Integration tests for OESDK relocation diagnostics in the checker."""

import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.services.toolchain_manager import checker


def _catalog():
    return [{
        "id": "test_arm",
        "compiler": "arm-linux-gnueabihf-",
        "sysroot": "sysroot",
    }]


def _check(root):
    with (
        patch.object(checker, "TOOLCHAIN_DIR", root),
        patch.object(checker, "list_toolchains", return_value=_catalog()),
    ):
        return checker.check_toolchain("test_arm")


def _make_elf64(interpreter):
    encoded = interpreter.encode() + b"\x00"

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


def test_not_installed():
    with TemporaryDirectory() as directory:
        result = _check(Path(directory))

    relocation = result["oesdk_relocation"]

    assert relocation["status"] == "not_applicable"
    assert relocation["relocation_required"] is None
    assert relocation["reason"] == "not_installed"


def test_installed_without_bin():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "test_arm").mkdir()

        result = _check(root)

    relocation = result["oesdk_relocation"]

    assert relocation["status"] == "not_applicable"
    assert relocation["reason"] == "not_an_oesdk_layout"


def test_installed_oesdk_relocation_candidate():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        toolchain = root / "test_arm"

        (toolchain / "bin").mkdir(parents=True)
        (toolchain / "sysroot").mkdir()

        native = (
            toolchain / "sysroots" / "x86_64-oesdk-linux"
        )

        native_bin = native / "usr" / "bin"
        native_bin.mkdir(parents=True)

        interpreter = (
            "/old/sdk/sysroots/"
            "x86_64-oesdk-linux/lib/ld-linux.so.2"
        )

        gcc = native_bin / "arm-linux-gcc"
        gcc.write_bytes(_make_elf64(interpreter))

        (toolchain / "relocate_sdk.py").write_text(
            "# mock script; must not execute\n",
            encoding="utf-8",
        )

        loader = native / "lib" / "ld-linux.so.2"
        loader.parent.mkdir(parents=True)
        loader.write_bytes(b"mock loader")

        result = _check(root)

    relocation = result["oesdk_relocation"]

    assert relocation["status"] == "relocation_candidate"
    assert relocation["relocation_required"] is True
    assert relocation["old_prefix"] == "/old/sdk"
    assert relocation["relocate_script_found"] is True
    assert relocation["sdk_loader_found"] is True

    assert "architectures" in result
    assert "compiler_capabilities" in result
