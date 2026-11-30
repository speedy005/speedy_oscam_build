"""Analyze ELF metadata from a single safe file snapshot."""

from dataclasses import dataclass

from .safe_files import (
    LibraryFileSnapshot,
    read_target_file,
)
from .elf_info import (
    ElfInfo,
    parse_elf_header,
)
from .elf_dynamic import (
    ElfDynamicInfo,
    parse_elf_dynamic,
)
from .elf_abi import (
    AbiResult,
    AbiStatus,
    compare_elf_abi,
)


class ElfSnapshotError(ValueError):
    """Invalid target ELF snapshot."""


@dataclass(frozen=True)
class ElfSnapshot:
    file: LibraryFileSnapshot
    elf: ElfInfo
    dynamic: ElfDynamicInfo
    abi: AbiResult | None

    @property
    def compatible(self):
        return (
            self.abi is not None
            and self.abi.status == AbiStatus.COMPATIBLE
        )

    def to_dict(self):
        return {
            "requested_path": self.file.requested_path,
            "real_path": self.file.real_path,
            "size_bytes": self.file.size_bytes,
            "sha256": self.file.sha256,
            "mode": self.file.mode,
            "elf": self.elf.to_dict(),
            "dynamic": self.dynamic.to_dict(),
            "abi": (
                self.abi.to_dict()
                if self.abi is not None
                else None
            ),
            "compatible": self.compatible,
        }


def inspect_elf_snapshot(
    sysroot,
    relative_path,
    *,
    target=None,
    role="library",
    max_bytes=128 * 1024**2,
):
    """Inspect exactly the bytes captured by safe file access."""

    if role not in (
        "library", "interpreter", "binary"
    ):
        raise ElfSnapshotError("Invalid ELF role.")

    if target is not None and not isinstance(
        target, ElfInfo
    ):
        raise ElfSnapshotError(
            "Invalid target ELF description."
        )

    snapshot = read_target_file(
        sysroot,
        relative_path,
        max_bytes=max_bytes,
    )

    if snapshot.mode & 0o6000:
        raise ElfSnapshotError(
            "Privileged ELF file mode is not permitted."
        )

    elf = parse_elf_header(snapshot.data)
    dynamic = parse_elf_dynamic(snapshot.data)

    if elf.architecture == "unknown":
        raise ElfSnapshotError(
            "Unknown ELF architecture."
        )

    if role == "library":
        if elf.file_type != "shared_object":
            raise ElfSnapshotError(
                "Expected shared ELF object."
            )

        if not dynamic.dynamic:
            raise ElfSnapshotError(
                "Missing dynamic ELF information."
            )

        if dynamic.interpreter is not None:
            raise ElfSnapshotError(
                "Library declares an interpreter."
            )

    else:
        if elf.file_type not in (
            "executable", "shared_object"
        ):
            raise ElfSnapshotError(
                "Invalid executable ELF type."
            )

        if (
            role == "interpreter"
            and dynamic.interpreter is not None
        ):
            raise ElfSnapshotError(
                "Nested ELF interpreter."
            )

    abi = (
        compare_elf_abi(target, elf)
        if target is not None
        else None
    )

    return ElfSnapshot(
        file=snapshot,
        elf=elf,
        dynamic=dynamic,
        abi=abi,
    )
