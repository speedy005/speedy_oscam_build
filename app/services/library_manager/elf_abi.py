"""Conservative ELF header ABI comparison."""

from dataclasses import dataclass, asdict
from enum import Enum

from .elf_info import ElfInfo, same_elf_architecture


class AbiStatus(str, Enum):
    COMPATIBLE = "compatible"
    INCOMPATIBLE = "incompatible"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class AbiResult:
    status: AbiStatus
    reasons: tuple[str, ...]

    def to_dict(self):
        result = asdict(self)
        result["status"] = self.status.value
        return result


def arm_float_abi(flags):
    value = flags & 0x600

    return {
        0x200: "soft",
        0x400: "hard",
    }.get(value, "unknown")


def compare_elf_abi(first, second):
    """Compare declared header ABI properties only."""

    if not isinstance(first, ElfInfo):
        raise ValueError("Invalid first ELF description.")

    if not isinstance(second, ElfInfo):
        raise ValueError("Invalid second ELF description.")

    errors = []
    unknown = []

    def compare(label, left, right):
        if left != right:
            errors.append(label + " mismatch.")

    def compare_known(label, left, right, valid):
        if left not in valid or right not in valid:
            unknown.append(label + " not established.")
        else:
            compare(label, left, right)

    if (
        first.architecture == "unknown"
        or second.architecture == "unknown"
    ):
        return AbiResult(
            AbiStatus.UNKNOWN,
            ("Unknown ELF architecture.",),
        )

    if not same_elf_architecture(first, second):
        return AbiResult(
            AbiStatus.INCOMPATIBLE,
            ("ELF architecture mismatch.",),
        )

    compare(
        "ELF ABI version",
        first.abi_version,
        second.abi_version,
    )

    if first.os_abi != second.os_abi:
        unknown.append("Different ELF OS ABI declarations.")

    a = first.flags
    b = second.flags
    machine = first.machine

    if machine == 40:
        compare_known(
            "ARM EABI",
            (a >> 24) & 0xff,
            (b >> 24) & 0xff,
            {1, 2, 3, 4, 5},
        )

        compare_known(
            "ARM float ABI",
            arm_float_abi(a),
            arm_float_abi(b),
            {"soft", "hard"},
        )

    elif machine == 8:
        compare("MIPS ABI2", a & 0x20, b & 0x20)
        compare("MIPS NaN2008", a & 0x400, b & 0x400)

        abi_a = a & 0xf000
        abi_b = b & 0xf000

        if abi_a and abi_b:
            compare("MIPS ABI", abi_a, abi_b)

        unknown.append(
            "MIPS ABI requires additional attributes."
        )

    elif machine == 243:
        compare("RISC-V float ABI", a & 0x6, b & 0x6)
        compare("RISC-V RVE", a & 0x8, b & 0x8)

    elif machine == 21:
        compare_known(
            "PowerPC64 ELF ABI",
            a & 0x3,
            b & 0x3,
            {1, 2},
        )

    elif machine not in (3, 62, 183):
        unknown.append(
            "Architecture-specific ABI not fully classified."
        )

    elif a != b:
        unknown.append("Different ELF architecture flags.")

    if errors:
        return AbiResult(
            AbiStatus.INCOMPATIBLE,
            tuple(errors + unknown),
        )

    if unknown:
        return AbiResult(
            AbiStatus.UNKNOWN,
            tuple(unknown),
        )

    return AbiResult(
        AbiStatus.COMPATIBLE,
        ("Checked ELF header ABI properties match.",),
    )


def compare_library_update_abi(installed_data, candidate_data):
    """Compare static ELF evidence for a library replacement.

    Matching headers and dynamic metadata do not establish
    complete binary or symbol-level compatibility.
    """
    from .elf_info import parse_elf_header
    from .elf_dynamic import parse_elf_dynamic
    from .library_policy import (
        classify_library,
        LibraryCategory,
    )

    if not all(
        isinstance(data, bytes)
        and 0 < len(data) <= 128 * 1024**2
        for data in (installed_data, candidate_data)
    ):
        raise ValueError("Invalid library comparison input.")

    installed_header = parse_elf_header(installed_data)
    candidate_header = parse_elf_header(candidate_data)

    header_result = compare_elf_abi(
        installed_header,
        candidate_header,
    )

    installed = parse_elf_dynamic(installed_data)
    candidate = parse_elf_dynamic(candidate_data)

    errors = []
    unknown = []

    if header_result.status == AbiStatus.INCOMPATIBLE:
        errors.extend(header_result.reasons)

    elif header_result.status == AbiStatus.UNKNOWN:
        unknown.extend(header_result.reasons)

    if not installed.dynamic or not candidate.dynamic:
        errors.append("Missing dynamic library metadata.")

    if installed.interpreter or candidate.interpreter:
        errors.append("Unexpected ELF interpreter.")

    if not installed.soname or not candidate.soname:
        unknown.append("Library SONAME not established.")

    elif installed.soname != candidate.soname:
        errors.append("Library SONAME changed.")

    for name in (installed.soname, candidate.soname):
        if name:
            category, family = classify_library(name)

            if category != LibraryCategory.ADDITIONAL:
                errors.append(
                    "Protected or unknown library: " + name
                )

    added_dependencies = sorted(
        set(candidate.needed) - set(installed.needed)
    )

    removed_dependencies = sorted(
        set(installed.needed) - set(candidate.needed)
    )

    if added_dependencies:
        unknown.append("New runtime dependencies require review.")

    if removed_dependencies:
        unknown.append("Removed runtime dependencies require review.")

    if (
        installed.rpath != candidate.rpath
        or installed.runpath != candidate.runpath
    ):
        unknown.append("Runtime search paths changed.")

    if errors:
        status = "incompatible"
    elif unknown:
        status = "review_required"
    else:
        status = "static_match"

    return {
        "status": status,
        "header_abi": header_result.to_dict(),
        "installed_soname": installed.soname,
        "candidate_soname": candidate.soname,
        "added_dependencies": added_dependencies,
        "removed_dependencies": removed_dependencies,
        "errors": errors,
        "review_reasons": unknown,
        "static_checks_passed": status == "static_match",
        "symbol_compatibility_verified": False,
        "compatibility_verified": False,
        "installation_authorized": False,
        "execution_authorized": False,
    }
