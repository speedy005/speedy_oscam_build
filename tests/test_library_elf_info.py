"""Synthetic ELF header tests."""

import struct

import pytest

from app.services.library_manager.elf_info import (
    ElfInfoError,
    parse_elf_header,
    read_elf_info,
    same_elf_architecture,
)


def make_elf(
    machine=40,
    bits=32,
    endian="little",
    file_type=3,
    flags=0,
):
    ident = bytearray(16)
    ident[:4] = bytes.fromhex("7f454c46")
    ident[4] = 1 if bits == 32 else 2
    ident[5] = 1 if endian == "little" else 2
    ident[6] = 1

    prefix = "<" if endian == "little" else ">"

    layout = (
        "HHIIIIIHHHHHH"
        if bits == 32
        else "HHIQQQIHHHHHH"
    )

    return bytes(ident) + struct.pack(
        prefix + layout,
        file_type,
        machine,
        1,
        0,
        0,
        0,
        flags,
        52 if bits == 32 else 64,
        0,
        0,
        0,
        0,
        0,
    )


@pytest.mark.parametrize(
    "machine,bits,endian,architecture",
    [
        (40, 32, "little", "arm"),
        (40, 32, "big", "arm"),
        (183, 64, "little", "aarch64"),
        (8, 32, "little", "mips"),
        (8, 32, "big", "mips"),
        (8, 64, "little", "mips"),
        (3, 32, "little", "x86"),
        (62, 64, "little", "x86_64"),
        (20, 32, "big", "powerpc"),
        (21, 64, "big", "powerpc64"),
        (42, 32, "little", "superh"),
        (2, 32, "big", "sparc"),
        (43, 64, "big", "sparc64"),
        (243, 32, "little", "riscv"),
        (243, 64, "little", "riscv"),
        (4, 32, "big", "m68k"),
        (45, 32, "little", "arc"),
        (93, 32, "little", "arc_compact"),
        (195, 32, "little", "arc_v2"),
    ],
)
def test_architecture(
    machine, bits, endian, architecture
):
    info = parse_elf_header(
        make_elf(machine, bits, endian)
    )

    assert info.architecture == architecture
    assert info.machine == machine
    assert info.bits == bits
    assert info.endian == endian
    assert info.file_type == "shared_object"


def test_unknown_machine():
    info = parse_elf_header(make_elf(machine=65535))
    assert info.architecture == "unknown"


def test_arm_flags():
    info = parse_elf_header(
        make_elf(flags=0x05000400)
    )
    assert info.flags == 0x05000400


def test_executable_type():
    info = parse_elf_header(
        make_elf(file_type=2)
    )
    assert info.file_type == "executable"


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not an elf file",
        bytes(64),
        make_elf()[:16],
        make_elf(bits=64)[:52],
        None,
        "invalid",
    ],
)
def test_invalid_header(data):
    with pytest.raises(ElfInfoError):
        parse_elf_header(data)


@pytest.mark.parametrize(
    "offset,value",
    [
        (4, 0),
        (4, 3),
        (5, 0),
        (5, 3),
        (6, 0),
        (20, 2),
        (40, 0),
    ],
)
def test_invalid_header_fields(offset, value):
    data = bytearray(make_elf())
    data[offset] = value

    with pytest.raises(ElfInfoError):
        parse_elf_header(bytes(data))


def test_read_file(tmp_path):
    path = tmp_path / "libssl.so.3"
    path.write_bytes(make_elf())

    assert read_elf_info(path).architecture == "arm"


def test_symlink_rejected(tmp_path):
    target = tmp_path / "libssl.so.3"
    target.write_bytes(make_elf())

    link = tmp_path / "libssl.so"
    link.symlink_to(target)

    with pytest.raises(OSError):
        read_elf_info(link)


def test_directory_rejected(tmp_path):
    with pytest.raises(ElfInfoError):
        read_elf_info(tmp_path)


def test_fifo_rejected(tmp_path):
    import os

    path = tmp_path / "fifo"
    os.mkfifo(path)

    with pytest.raises(ElfInfoError):
        read_elf_info(path)


def test_matching_architecture():
    first = parse_elf_header(make_elf())
    second = parse_elf_header(
        make_elf(file_type=2)
    )

    assert same_elf_architecture(first, second)


@pytest.mark.parametrize(
    "machine,bits,endian",
    [
        (183, 64, "little"),
        (40, 32, "big"),
        (40, 64, "little"),
        (8, 32, "little"),
    ],
)
def test_architecture_mismatch(
    machine, bits, endian
):
    first = parse_elf_header(make_elf())
    second = parse_elf_header(
        make_elf(machine, bits, endian)
    )

    assert not same_elf_architecture(first, second)


def test_unknown_architecture_not_compatible():
    info = parse_elf_header(
        make_elf(machine=65535)
    )

    assert not same_elf_architecture(info, info)
