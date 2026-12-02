"""Offline tests for ELF ABI comparison."""

from dataclasses import replace

import pytest

from app.services.library_manager.elf_info import (
    ElfInfo,
    MACHINES,
)

from app.services.library_manager.elf_abi import (
    AbiStatus,
    arm_float_abi,
    compare_elf_abi,
)


def elf(machine=40, bits=32, flags=0x05000400):
    return ElfInfo(
        architecture=MACHINES.get(machine, "unknown"),
        machine=machine,
        bits=bits,
        endian="little",
        file_type="shared_object",
        os_abi=0,
        abi_version=0,
        flags=flags,
    )


@pytest.mark.parametrize(
    "flags,expected",
    [
        (0x200, "soft"),
        (0x400, "hard"),
        (0x600, "unknown"),
        (0, "unknown"),
    ],
)
def test_arm_float_abi(flags, expected):
    assert arm_float_abi(flags) == expected


def test_arm_hard_float_compatible():
    assert compare_elf_abi(
        elf(), elf()
    ).status == AbiStatus.COMPATIBLE


def test_arm_soft_float_compatible():
    info = elf(flags=0x05000200)

    assert compare_elf_abi(
        info, info
    ).status == AbiStatus.COMPATIBLE


def test_arm_float_mismatch():
    result = compare_elf_abi(
        elf(),
        elf(flags=0x05000200),
    )

    assert result.status == AbiStatus.INCOMPATIBLE


def test_arm_eabi_mismatch():
    result = compare_elf_abi(
        elf(),
        elf(flags=0x04000400),
    )

    assert result.status == AbiStatus.INCOMPATIBLE


def test_arm_unknown_float():
    result = compare_elf_abi(
        elf(),
        elf(flags=0x05000000),
    )

    assert result.status == AbiStatus.UNKNOWN


def test_arm_unknown_eabi():
    info = elf(flags=0x400)

    assert compare_elf_abi(
        info, info
    ).status == AbiStatus.UNKNOWN


def test_machine_mismatch():
    result = compare_elf_abi(
        elf(),
        elf(machine=183, bits=64, flags=0),
    )

    assert result.status == AbiStatus.INCOMPATIBLE


def test_endian_mismatch():
    result = compare_elf_abi(
        elf(),
        replace(elf(), endian="big"),
    )

    assert result.status == AbiStatus.INCOMPATIBLE


def test_unknown_machine():
    info = elf(machine=65535)

    assert compare_elf_abi(
        info, info
    ).status == AbiStatus.UNKNOWN


def test_mips_abi2_mismatch():
    first = elf(machine=8, flags=0)
    second = replace(first, flags=0x20)

    assert compare_elf_abi(
        first, second
    ).status == AbiStatus.INCOMPATIBLE


def test_mips_nan_mismatch():
    first = elf(machine=8, flags=0)
    second = replace(first, flags=0x400)

    assert compare_elf_abi(
        first, second
    ).status == AbiStatus.INCOMPATIBLE


def test_mips_abi_mismatch():
    first = elf(machine=8, flags=0x1000)
    second = replace(first, flags=0x2000)

    assert compare_elf_abi(
        first, second
    ).status == AbiStatus.INCOMPATIBLE


def test_mips_requires_attributes():
    info = elf(machine=8, flags=0x1000)

    assert compare_elf_abi(
        info, info
    ).status == AbiStatus.UNKNOWN


def test_riscv_float_mismatch():
    first = elf(machine=243, bits=64, flags=0)
    second = replace(first, flags=4)

    assert compare_elf_abi(
        first, second
    ).status == AbiStatus.INCOMPATIBLE


def test_riscv_rve_mismatch():
    first = elf(machine=243, flags=0)
    second = replace(first, flags=8)

    assert compare_elf_abi(
        first, second
    ).status == AbiStatus.INCOMPATIBLE


def test_riscv_matching_abi():
    info = elf(machine=243, bits=64, flags=4)

    assert compare_elf_abi(
        info, info
    ).status == AbiStatus.COMPATIBLE


def test_powerpc64_abi_mismatch():
    first = elf(machine=21, bits=64, flags=1)
    second = replace(first, flags=2)

    assert compare_elf_abi(
        first, second
    ).status == AbiStatus.INCOMPATIBLE


def test_powerpc64_unknown_abi():
    info = elf(machine=21, bits=64, flags=0)

    assert compare_elf_abi(
        info, info
    ).status == AbiStatus.UNKNOWN


def test_powerpc64_matching_abi():
    info = elf(machine=21, bits=64, flags=2)

    assert compare_elf_abi(
        info, info
    ).status == AbiStatus.COMPATIBLE


@pytest.mark.parametrize(
    "machine,bits",
    [(3, 32), (62, 64), (183, 64)],
)
def test_basic_matching_abi(machine, bits):
    info = elf(machine=machine, bits=bits, flags=0)

    assert compare_elf_abi(
        info, info
    ).status == AbiStatus.COMPATIBLE


def test_os_abi_difference():
    result = compare_elf_abi(
        elf(),
        replace(elf(), os_abi=3),
    )

    assert result.status == AbiStatus.UNKNOWN


def test_abi_version_difference():
    result = compare_elf_abi(
        elf(),
        replace(elf(), abi_version=1),
    )

    assert result.status == AbiStatus.INCOMPATIBLE


def test_unclassified_architecture_abi():
    info = elf(machine=42, flags=0)

    assert compare_elf_abi(
        info, info
    ).status == AbiStatus.UNKNOWN


@pytest.mark.parametrize(
    "first,second",
    [(None, elf()), (elf(), None)],
)
def test_invalid_input(first, second):
    with pytest.raises(ValueError):
        compare_elf_abi(first, second)


def test_serialization():
    result = compare_elf_abi(elf(), elf())

    assert result.to_dict()["status"] == "compatible"
    assert result.to_dict()["reasons"]
