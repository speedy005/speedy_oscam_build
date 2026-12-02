"""Tests for passive S3-compatible architecture inspection."""

import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from app.services.toolchain_manager.architecture import (
    get_build_architecture,
    get_host_architecture,
    get_target_architecture_hint,
)


@pytest.mark.parametrize(
    ("machine", "expected"),
    [
        (3, "i386"),
        (20, "powerpc"),
        (21, "powerpc64"),
        (40, "arm"),
        (62, "x86_64"),
        (183, "aarch64"),
        (243, "riscv"),
    ],
)
@pytest.mark.parametrize("byte_order", ["little", "big"])
def test_host_architecture_from_elf(machine, expected, byte_order):
    with TemporaryDirectory() as directory:
        binary = Path(directory) / "ranlib"
        header = bytearray(20)
        header[:4] = b"\x7fELF"
        header[4] = 2
        header[5] = 1 if byte_order == "little" else 2
        header[18:20] = struct.pack(
            "<H" if byte_order == "little" else ">H",
            machine,
        )
        binary.write_bytes(header)

        result = get_host_architecture(binary)

        assert result["architecture"] == expected
        assert result["verified"] is True
        assert result["source"] == "elf_header"


def test_host_rejects_non_elf():
    with TemporaryDirectory() as directory:
        binary = Path(directory) / "ranlib"
        binary.write_text("#!/bin/sh\\n", encoding="utf-8")
        result = get_host_architecture(binary)
        assert result["architecture"] is None
        assert result["verified"] is False


def test_host_rejects_symlink():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / "real-ranlib"
        target.write_bytes(b"not an ELF")
        link = root / "ranlib"
        link.symlink_to(target)
        assert get_host_architecture(link)["verified"] is False


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        ("arm-linux-gnueabihf-", "arm"),
        ("aarch64-linux-gnu-", "aarch64"),
        ("powerpc-linux-", "powerpc"),
        ("x86_64-linux-gnu-", "x86_64"),
        ("", None),
        ("invalid", None),
        ("../arm-", None),
    ],
)
def test_target_hint(prefix, expected):
    result = get_target_architecture_hint(prefix)
    assert result["architecture"] == expected
    assert result["verified"] is False


def test_build_architecture():
    with patch(
        "app.services.toolchain_manager.architecture.platform.machine",
        return_value="x86_64",
    ):
        result = get_build_architecture()

    assert result == {
        "architecture": "x86_64",
        "source": "platform.machine",
        "verified": True,
    }
