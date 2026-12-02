"""Offline target multiarch directory tests."""

from types import SimpleNamespace
import json
import zipfile

import pytest

from app.services.build_engine.library_packaging import (
    multiarch_directories,
)

from tests.test_library_build_integration import (
    environment,
    package,
)


@pytest.mark.parametrize(
    "machine,bits,endian,flags,triplet",
    [
        (40, 32, "little", 0x400,
         "arm-linux-gnueabihf"),
        (40, 32, "little", 0x200,
         "arm-linux-gnueabi"),
        (40, 32, "big", 0x400,
         "armeb-linux-gnueabihf"),
        (183, 64, "little", 0,
         "aarch64-linux-gnu"),
        (183, 64, "big", 0,
         "aarch64_be-linux-gnu"),
        (8, 32, "little", 0,
         "mipsel-linux-gnu"),
        (8, 32, "big", 0,
         "mips-linux-gnu"),
        (20, 32, "big", 0,
         "powerpc-linux-gnu"),
        (21, 64, "little", 0,
         "powerpc64le-linux-gnu"),
        (21, 64, "big", 0,
         "powerpc64-linux-gnu"),
        (42, 32, "little", 0,
         "sh4-linux-gnu"),
        (3, 32, "little", 0,
         "i386-linux-gnu"),
        (62, 64, "little", 0,
         "x86_64-linux-gnu"),
        (243, 64, "little", 0,
         "riscv64-linux-gnu"),
    ],
)
def test_target_directories(
    tmp_path, machine, bits,
    endian, flags, triplet
):
    elf = SimpleNamespace(
        machine=machine,
        bits=bits,
        endian=endian,
        flags=flags,
    )

    lib = f"usr/lib/{triplet}"
    pc = f"{lib}/pkgconfig"
    inc = f"usr/include/{triplet}"

    for directory in (lib, pc, inc):
        (tmp_path / directory).mkdir(
            parents=True,
            exist_ok=True,
        )

    result = multiarch_directories(
        tmp_path, elf
    )

    assert result == (
        (lib,),
        (pc,),
        (inc,),
    )


@pytest.mark.parametrize(
    "flags", [0, 0x600]
)
def test_ambiguous_arm_float_abi(
    tmp_path, flags
):
    elf = SimpleNamespace(
        machine=40,
        bits=32,
        endian="little",
        flags=flags,
    )

    (
        tmp_path
        / "usr/lib/arm-linux-gnueabihf"
    ).mkdir(parents=True)

    assert multiarch_directories(
        tmp_path, elf
    ) == ((), (), ())


def test_unknown_architecture(tmp_path):
    elf = SimpleNamespace(
        machine=999,
        bits=64,
        endian="little",
        flags=0,
    )

    assert multiarch_directories(
        tmp_path, elf
    ) == ((), (), ())


def test_foreign_architecture_ignored(tmp_path):
    elf = SimpleNamespace(
        machine=40,
        bits=32,
        endian="little",
        flags=0x400,
    )

    (
        tmp_path
        / "usr/lib/x86_64-linux-gnu"
    ).mkdir(parents=True)

    assert multiarch_directories(
        tmp_path, elf
    ) == ((), (), ())


def test_symlink_directory_rejected(tmp_path):
    root = tmp_path / "sysroot"
    outside = tmp_path / "outside"

    outside.mkdir()

    (root / "usr/lib").mkdir(
        parents=True
    )

    (
        root
        / "usr/lib/arm-linux-gnueabihf"
    ).symlink_to(
        outside,
        target_is_directory=True,
    )

    elf = SimpleNamespace(
        machine=40,
        bits=32,
        endian="little",
        flags=0x400,
    )

    assert multiarch_directories(
        root, elf
    ) == ((), (), ())


def test_arm_packaging(environment):
    relative = (
        "usr/lib/arm-linux-gnueabihf"
    )

    directory = environment.root / relative
    directory.mkdir(parents=True)

    original = (
        environment.root
        / "lib/libssl.so.3"
    )

    original.rename(
        directory / original.name
    )

    result = package(environment)

    assert result["status"] == "review_required"

    assert relative in (
        result["multiarch_library_paths"]
    )

    assert environment.archive.exists()


def test_multiarch_version(environment):
    directory = (
        environment.root
        / "usr/lib/arm-linux-gnueabihf"
        / "pkgconfig"
    )

    directory.mkdir(parents=True)

    (directory / "openssl.pc").write_text(
        "prefix=/usr\n"
        "Name: OpenSSL\n"
        "Description: Synthetic metadata\n"
        "Version: 3.6.5\n"
        "Libs: -lssl -lcrypto\n",
        encoding="utf-8",
    )

    result = package(environment)

    assert result["status"] == "review_required"

    with zipfile.ZipFile(
        environment.archive
    ) as archive:
        manifest = json.loads(
            archive.read("manifest.json")
        )

    assert manifest["libraries"][0][
        "version_info"
    ]["version"] == "3.6.5"
