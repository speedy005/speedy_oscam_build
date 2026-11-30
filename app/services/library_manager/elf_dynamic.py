"""Inspect ELF runtime dependencies without executing binaries."""

from dataclasses import dataclass, asdict
import os
import stat
import struct

from .elf_info import parse_elf_header


class ElfDynamicError(ValueError):
    """Invalid or unsupported ELF dynamic information."""


@dataclass(frozen=True)
class ElfDynamicInfo:
    needed: tuple[str, ...]
    soname: str | None
    rpath: str | None
    runpath: str | None
    interpreter: str | None
    dynamic: bool

    def to_dict(self):
        return asdict(self)


MAX_PROGRAM_HEADERS = 4096
MAX_DYNAMIC_BYTES = 1024 * 1024
MAX_STRING_BYTES = 16 * 1024 * 1024
MAX_STRING_LENGTH = 4096


def parse_elf_dynamic(data):
    """Read bounded dynamic metadata from ELF bytes."""

    if not isinstance(data, bytes):
        raise ElfDynamicError("ELF input must be bytes.")

    info = parse_elf_header(data)
    prefix = "<" if info.endian == "little" else ">"

    is_32 = info.bits == 32

    header_format = (
        "HHIIIIIHHHHHH"
        if is_32 else "HHIQQQIHHHHHH"
    )

    header = struct.unpack_from(
        prefix + header_format, data, 16
    )

    phoff = header[4]
    phentsize = header[8]
    phnum = header[9]

    ph_format = (
        "IIIIIIII"
        if is_32 else "IIQQQQQQ"
    )

    expected_size = struct.calcsize(
        prefix + ph_format
    )

    def read_region(offset, size):
        if (
            offset < 0
            or size < 0
            or offset > len(data)
            or size > len(data) - offset
        ):
            raise ElfDynamicError(
                "ELF region outside file."
            )

        return data[offset:offset + size]

    if phnum > MAX_PROGRAM_HEADERS:
        raise ElfDynamicError(
            "Too many ELF program headers."
        )

    if phnum and (
        phentsize != expected_size
        or phoff < header[7]
    ):
        raise ElfDynamicError(
            "Invalid ELF program header table."
        )

    read_region(phoff, phnum * phentsize)

    loads = []
    dynamic = None
    interpreter = None

    for index in range(phnum):
        fields = struct.unpack_from(
            prefix + ph_format,
            data,
            phoff + index * phentsize,
        )

        if is_32:
            kind, offset, address, _, size, memsize, _, _ = fields
        else:
            kind, _, offset, address, _, size, memsize, _ = fields

        if kind in (1, 2, 3):
            if offset > len(data) or size > len(data) - offset:
                raise ElfDynamicError(
                    "ELF segment outside file."
                )

        if kind == 1:
            if size > memsize:
                raise ElfDynamicError(
                    "Invalid ELF load segment."
                )

            loads.append((address, offset, size))

        elif kind == 2:
            if dynamic is not None:
                raise ElfDynamicError(
                    "Multiple dynamic segments."
                )

            if not size or size > MAX_DYNAMIC_BYTES:
                raise ElfDynamicError(
                    "Invalid dynamic segment size."
                )

            dynamic = read_region(offset, size)

        elif kind == 3:
            if interpreter is not None:
                raise ElfDynamicError(
                    "Multiple ELF interpreters."
                )

            if not size or size > MAX_STRING_LENGTH:
                raise ElfDynamicError(
                    "Invalid interpreter size."
                )

            raw = read_region(offset, size)

            if (
                not raw.endswith(bytes(1))
                or bytes(1) in raw[:-1]
            ):
                raise ElfDynamicError(
                    "Invalid ELF interpreter."
                )

            interpreter = raw[:-1].decode(
                "utf-8", errors="strict"
            )

            if not interpreter.startswith("/"):
                raise ElfDynamicError(
                    "Invalid interpreter path."
                )

    if dynamic is None:
        return ElfDynamicInfo(
            (), None, None, None,
            interpreter, False,
        )

    dyn_format = prefix + (
        "iI" if is_32 else "qQ"
    )

    entry_size = struct.calcsize(dyn_format)

    if len(dynamic) % entry_size:
        raise ElfDynamicError(
            "Misaligned dynamic segment."
        )

    tags = {}
    terminated = False

    for tag, value in struct.iter_unpack(
        dyn_format, dynamic
    ):
        if tag == 0:
            terminated = True
            break

        tags.setdefault(tag, []).append(value)

    if not terminated:
        raise ElfDynamicError(
            "Missing DT_NULL terminator."
        )

    def single(tag):
        values = tags.get(tag, [])

        if len(values) > 1:
            raise ElfDynamicError(
                "Duplicate dynamic singleton tag."
            )

        return values[0] if values else None

    string_address = single(5)
    string_size = single(10)

    offsets = tags.get(1, [])
    soname = single(14)
    rpath = single(15)
    runpath = single(29)

    if not offsets and all(
        value is None
        for value in (soname, rpath, runpath)
    ):
        return ElfDynamicInfo(
            (), None, None, None,
            interpreter, True,
        )

    if (
        string_address is None
        or string_size is None
        or not 0 < string_size <= MAX_STRING_BYTES
    ):
        raise ElfDynamicError(
            "Invalid dynamic string table."
        )

    matches = set()

    for address, offset, size in loads:
        delta = string_address - address

        if (
            0 <= delta <= size
            and string_size <= size - delta
        ):
            matches.add(offset + delta)

    if len(matches) != 1:
        raise ElfDynamicError(
            "Cannot map dynamic string table."
        )

    strings = read_region(
        matches.pop(), string_size
    )

    def get_string(offset):
        if offset is None:
            return None

        if not 0 <= offset < len(strings):
            raise ElfDynamicError(
                "Invalid dynamic string offset."
            )

        end = strings.find(
            bytes(1),
            offset,
            min(
                len(strings),
                offset + MAX_STRING_LENGTH,
            ),
        )

        if end < 0:
            raise ElfDynamicError(
                "Unterminated dynamic string."
            )

        try:
            value = strings[offset:end].decode(
                "utf-8", errors="strict"
            )
        except UnicodeDecodeError as exc:
            raise ElfDynamicError(
                "Invalid dynamic string encoding."
            ) from exc

        if any(
            ord(char) < 32 or ord(char) == 127
            for char in value
        ):
            raise ElfDynamicError(
                "Unsafe dynamic string."
            )

        return value

    needed = tuple(
        get_string(offset) for offset in offsets
    )

    if any(not name for name in needed):
        raise ElfDynamicError(
            "Empty dependency name."
        )

    return ElfDynamicInfo(
        needed=needed,
        soname=get_string(soname),
        rpath=get_string(rpath),
        runpath=get_string(runpath),
        interpreter=interpreter,
        dynamic=True,
    )


def read_elf_dynamic(path, *, max_bytes=128 * 1024**2):
    """Read a bounded regular ELF file."""

    if type(max_bytes) is not int or max_bytes <= 0:
        raise ElfDynamicError("Invalid ELF size limit.")

    fd = os.open(
        path,
        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
    )

    with os.fdopen(fd, "rb") as handle:
        before = os.fstat(handle.fileno())

        if not stat.S_ISREG(before.st_mode):
            raise ElfDynamicError(
                "ELF input is not a regular file."
            )

        if before.st_size > max_bytes:
            raise ElfDynamicError(
                "ELF file exceeds size limit."
            )

        data = handle.read(before.st_size + 1)
        after = os.fstat(handle.fileno())

        if (
            len(data) != before.st_size
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
        ):
            raise ElfDynamicError(
                "ELF file changed during reading."
            )

        return parse_elf_dynamic(data)
