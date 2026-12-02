"""Integration tests for passive architecture metadata in the checker."""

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
        patch(
            "app.services.toolchain_manager.architecture.platform.machine",
            return_value="x86_64",
        ),
    ):
        return checker.check_toolchain("test_arm")


def test_not_installed():
    with TemporaryDirectory() as directory:
        result = _check(Path(directory))

    architectures = result["architectures"]
    assert architectures["build"]["architecture"] == "x86_64"
    assert architectures["host"]["architecture"] is None
    assert architectures["target"]["architecture"] is None


def test_installed_without_bin():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "test_arm").mkdir()
        result = _check(root)

    architectures = result["architectures"]
    assert architectures["host"]["verified"] is False
    assert architectures["target"]["architecture"] == "arm"
    assert architectures["target"]["verified"] is False


def test_installed_with_elf_ranlib():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        bin_dir = root / "test_arm" / "bin"
        bin_dir.mkdir(parents=True)
        (root / "test_arm" / "sysroot").mkdir()

        gcc = bin_dir / "arm-linux-gnueabihf-gcc"
        gcc.write_bytes(b"mock compiler")
        gcc.chmod(0o755)

        header = bytearray(20)
        header[:4] = bytes.fromhex("7f454c46")
        header[4] = 2
        header[5] = 1
        header[18:20] = struct.pack("<H", 62)

        ranlib = bin_dir / "arm-linux-gnueabihf-ranlib"
        ranlib.write_bytes(header)

        result = _check(root)

    architectures = result["architectures"]
    assert architectures["build"]["architecture"] == "x86_64"
    assert architectures["host"]["architecture"] == "x86_64"
    assert architectures["host"]["verified"] is True
    assert architectures["target"]["architecture"] == "arm"
    assert architectures["target"]["verified"] is False
