"""Synthetic ELF dynamic metadata tests."""

import struct
import pytest

from app.services.library_manager.elf_dynamic import (
    ElfDynamicError,
    parse_elf_dynamic,
    read_elf_dynamic,
)


def make_elf(
    bits=32,
    endian="little",
    tags=None,
    dynamic=True,
    interpreter=True,
):
    prefix = "<" if endian == "little" else ">"
    is_32 = bits == 32

    ehsize = 52 if is_32 else 64
    phsize = 32 if is_32 else 56

    ident = bytearray(16)
    ident[:4] = bytes.fromhex("7f454c46")
    ident[4] = 1 if is_32 else 2
    ident[5] = 1 if endian == "little" else 2
    ident[6] = 1

    strings = bytes(1).join([
        b"",
        b"libssl.so.3",
        b"libcrypto.so.3",
        b"libtest.so.1",
        b"/usr/lib",
        b"$ORIGIN/lib",
        b"",
    ])

    address = 0x10000
    str_offset = 1024
    dyn_offset = 512
    interp_offset = 400

    if tags is None:
        tags = [
            (5, address + str_offset),
            (10, len(strings)),
            (1, strings.index(b"libssl")),
            (1, strings.index(b"libcrypto")),
            (14, strings.index(b"libtest")),
            (15, strings.index(b"/usr/lib")),
            (29, strings.index(b"$ORIGIN")),
            (0, 0),
        ]

    dyn_format = prefix + (
        "iI" if is_32 else "qQ"
    )

    dyn_data = b"".join(
        struct.pack(dyn_format, tag, value)
        for tag, value in tags
    )

    interp = b"/lib/ld-linux.so.3" + bytes(1)

    data = bytearray(2048)

    def ph(kind, offset, size):
        if is_32:
            return struct.pack(
                prefix + "IIIIIIII",
                kind, offset, address + offset,
                address + offset, size, size,
                4, 4,
            )

        return struct.pack(
            prefix + "IIQQQQQQ",
            kind, 4, offset, address + offset,
            address + offset, size, size, 8,
        )

    headers = [ph(1, 0, len(data))]

    if dynamic:
        headers.append(
            ph(2, dyn_offset, len(dyn_data))
        )

    if interpreter:
        headers.append(
            ph(3, interp_offset, len(interp))
        )

    header_format = (
        "HHIIIIIHHHHHH"
        if is_32 else "HHIQQQIHHHHHH"
    )

    header = bytes(ident) + struct.pack(
        prefix + header_format,
        3, 40 if is_32 else 183, 1,
        0, ehsize, 0, 0,
        ehsize, phsize, len(headers),
        0, 0, 0,
    )

    data[:ehsize] = header

    for index, entry in enumerate(headers):
        offset = ehsize + index * phsize
        data[offset:offset + phsize] = entry

    data[str_offset:str_offset + len(strings)] = strings
    data[dyn_offset:dyn_offset + len(dyn_data)] = dyn_data
    data[interp_offset:interp_offset + len(interp)] = interp

    return bytes(data)


@pytest.mark.parametrize("bits", [32, 64])
@pytest.mark.parametrize("endian", ["little", "big"])
def test_dynamic_metadata(bits, endian):
    result = parse_elf_dynamic(
        make_elf(bits, endian)
    )

    assert result.needed == (
        "libssl.so.3",
        "libcrypto.so.3",
    )

    assert result.soname == "libtest.so.1"
    assert result.rpath == "/usr/lib"
    assert result.runpath == "$ORIGIN/lib"
    assert result.interpreter == "/lib/ld-linux.so.3"
    assert result.dynamic is True


def test_static_binary():
    result = parse_elf_dynamic(
        make_elf(
            dynamic=False,
            interpreter=False,
        )
    )

    assert result.dynamic is False
    assert result.needed == ()
    assert result.interpreter is None


def test_no_interpreter():
    result = parse_elf_dynamic(
        make_elf(interpreter=False)
    )

    assert result.interpreter is None
    assert result.dynamic is True


def test_empty_dynamic_table():
    result = parse_elf_dynamic(
        make_elf(tags=[(0, 0)])
    )

    assert result.needed == ()
    assert result.dynamic is True


@pytest.mark.parametrize(
    "tags",
    [
        [(1, 1), (0, 0)],
        [(1, 1), (5, 0), (10, 32), (0, 0)],
        [(1, 999), (5, 0x10400), (10, 32), (0, 0)],
        [(1, 1), (5, 0x10400), (10, 0), (0, 0)],
        [(1, 1), (5, 0x10400), (10, 32)],
        [(5, 1), (5, 2), (0, 0)],
        [(14, 1), (14, 2), (0, 0)],
        [(1, 0), (5, 0x10400), (10, 32), (0, 0)],
    ],
)
def test_invalid_dynamic_tags(tags):
    with pytest.raises(ElfDynamicError):
        parse_elf_dynamic(make_elf(tags=tags))


def test_truncated_file():
    with pytest.raises(ElfDynamicError):
        parse_elf_dynamic(make_elf()[:600])


def test_program_header_limit():
    data = bytearray(make_elf())
    struct.pack_into("<H", data, 44, 4097)

    with pytest.raises(ElfDynamicError):
        parse_elf_dynamic(bytes(data))


def test_invalid_program_header_size():
    data = bytearray(make_elf())
    struct.pack_into("<H", data, 42, 1)

    with pytest.raises(ElfDynamicError):
        parse_elf_dynamic(bytes(data))


def test_read_dynamic_file(tmp_path):
    path = tmp_path / "libtest.so"
    path.write_bytes(make_elf())

    result = read_elf_dynamic(path)

    assert result.soname == "libtest.so.1"


def test_file_size_limit(tmp_path):
    path = tmp_path / "libtest.so"
    path.write_bytes(make_elf())

    with pytest.raises(ElfDynamicError):
        read_elf_dynamic(path, max_bytes=100)


def test_symlink_rejected(tmp_path):
    path = tmp_path / "libtest.so.1"
    path.write_bytes(make_elf())

    link = tmp_path / "libtest.so"
    link.symlink_to(path)

    with pytest.raises(OSError):
        read_elf_dynamic(link)


@pytest.mark.parametrize(
    "limit", [0, -1, True, None, "100"]
)
def test_invalid_limit(tmp_path, limit):
    with pytest.raises(ElfDynamicError):
        read_elf_dynamic(
            tmp_path / "missing",
            max_bytes=limit,
        )


def test_serialization():
    result = parse_elf_dynamic(make_elf())

    assert result.to_dict()["dynamic"] is True
    assert result.to_dict()["soname"] == "libtest.so.1"
