"""Read ELF headers without executing target binaries."""

from dataclasses import dataclass, asdict
import os
import stat
import struct


class ElfInfoError(ValueError):
    """Invalid or unsupported ELF header."""


MACHINES = {
    2: "sparc",
    3: "x86",
    4: "m68k",
    8: "mips",
    20: "powerpc",
    21: "powerpc64",
    40: "arm",
    42: "superh",
    43: "sparc64",
    45: "arc",
    62: "x86_64",
    93: "arc_compact",
    183: "aarch64",
    195: "arc_v2",
    243: "riscv",
}

FILE_TYPES = {
    0: "none",
    1: "relocatable",
    2: "executable",
    3: "shared_object",
    4: "core",
}


@dataclass(frozen=True)
class ElfInfo:
    architecture: str
    machine: int
    bits: int
    endian: str
    file_type: str
    os_abi: int
    abi_version: int
    flags: int

    def to_dict(self):
        return asdict(self)


def parse_elf_header(data):
    """Parse a complete ELF32 or ELF64 file header."""

    if not isinstance(data, bytes):
        raise ElfInfoError("ELF header must be bytes.")

    if len(data) < 16 or data[:4] != bytes.fromhex("7f454c46"):
        raise ElfInfoError("Invalid ELF magic.")

    elf_class = data[4]
    encoding = data[5]

    if elf_class not in (1, 2):
        raise ElfInfoError("Invalid ELF class.")

    if encoding not in (1, 2):
        raise ElfInfoError("Invalid ELF byte order.")

    if data[6] != 1:
        raise ElfInfoError("Invalid ELF identification version.")

    bits = 32 if elf_class == 1 else 64
    endian = "little" if encoding == 1 else "big"
    prefix = "<" if encoding == 1 else ">"

    expected_size = 52 if bits == 32 else 64

    if len(data) < expected_size:
        raise ElfInfoError("Truncated ELF header.")

    layout = (
        "HHIIIIIHHHHHH"
        if bits == 32
        else "HHIQQQIHHHHHH"
    )

    fields = struct.unpack_from(
        prefix + layout,
        data,
        16,
    )

    file_type = fields[0]
    machine = fields[1]
    version = fields[2]
    flags = fields[6]
    header_size = fields[7]

    if version != 1:
        raise ElfInfoError("Invalid ELF version.")

    if header_size != expected_size:
        raise ElfInfoError("Invalid ELF header size.")

    return ElfInfo(
        architecture=MACHINES.get(
            machine, "unknown"
        ),
        machine=machine,
        bits=bits,
        endian=endian,
        file_type=FILE_TYPES.get(
            file_type, "unknown"
        ),
        os_abi=data[7],
        abi_version=data[8],
        flags=flags,
    )


def read_elf_info(path):
    """Read only the fixed-size ELF header."""

    fd = os.open(
        path,
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK,
    )

    try:
        info = os.fstat(fd)

        if not stat.S_ISREG(info.st_mode):
            raise ElfInfoError(
                "ELF input is not a regular file."
            )

        data = os.read(fd, 64)

        return parse_elf_header(data)

    finally:
        os.close(fd)


def same_elf_architecture(first, second):
    """Compare basic architecture properties, not full ABI."""

    if not isinstance(first, ElfInfo):
        raise ElfInfoError("Invalid first ELF description.")

    if not isinstance(second, ElfInfo):
        raise ElfInfoError("Invalid second ELF description.")

    if (
        first.architecture == "unknown"
        or second.architecture == "unknown"
    ):
        return False

    return (
        first.machine == second.machine
        and first.bits == second.bits
        and first.endian == second.endian
    )
