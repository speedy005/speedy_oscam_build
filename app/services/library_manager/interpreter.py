"""Read-only target ELF interpreter validation."""

from dataclasses import dataclass, asdict
from pathlib import Path
from enum import Enum
import os
import stat

from .elf_info import read_elf_info
from .elf_dynamic import read_elf_dynamic
from .elf_abi import compare_elf_abi, AbiStatus
from .search_paths import interpreter_relative_path


class InterpreterStatus(str, Enum):
    NOT_REQUIRED = "not_required"
    VERIFIED = "verified"
    MISSING = "missing"
    UNSAFE_PATH = "unsafe_path"
    INVALID_ELF = "invalid_elf"
    INCOMPATIBLE = "incompatible"
    UNKNOWN_ABI = "unknown_abi"


@dataclass(frozen=True)
class InterpreterReport:
    status: InterpreterStatus
    interpreter: str | None
    relative_path: str | None = None
    real_path: str | None = None
    reasons: tuple[str, ...] = ()

    @property
    def successful(self):
        return self.status in (
            InterpreterStatus.NOT_REQUIRED,
            InterpreterStatus.VERIFIED,
        )

    def to_dict(self):
        result = asdict(self)
        result["status"] = self.status.value
        result["successful"] = self.successful
        return result


def inspect_interpreter(binary, sysroot):
    """Validate the declared loader inside the target sysroot."""

    root = Path(os.path.abspath(sysroot))
    binary = Path(binary)

    for component in (*reversed(root.parents), root):
        if component.is_symlink():
            raise ValueError("Unsafe sysroot path.")

    if not root.is_dir():
        raise ValueError("Invalid sysroot directory.")

    target = read_elf_info(binary)
    metadata = read_elf_dynamic(binary)
    interpreter = metadata.interpreter

    if target.file_type not in (
        "executable", "shared_object"
    ):
        raise ValueError("Unsupported target ELF type.")

    if interpreter is None:
        return InterpreterReport(
            InterpreterStatus.NOT_REQUIRED,
            None,
        )

    try:
        relative = interpreter_relative_path(
            interpreter
        )
    except ValueError as exc:
        return InterpreterReport(
            InterpreterStatus.UNSAFE_PATH,
            interpreter,
            reasons=(str(exc),),
        )

    candidate = root / relative

    try:
        current = root

        for part in Path(relative).parts:
            current = current / part

            if current.is_symlink():
                link = os.readlink(current)

                if os.path.isabs(link):
                    raise ValueError(
                        "Absolute loader symlink."
                    )

                current = current.resolve(strict=True)
                current.relative_to(root)

        real = candidate.resolve(strict=True)
        real_relative = real.relative_to(root).as_posix()

        if not stat.S_ISREG(real.stat().st_mode):
            raise ValueError(
                "Loader is not a regular file."
            )

    except FileNotFoundError:
        return InterpreterReport(
            InterpreterStatus.MISSING,
            interpreter,
            relative_path=relative,
        )

    except (OSError, ValueError, RuntimeError) as exc:
        return InterpreterReport(
            InterpreterStatus.UNSAFE_PATH,
            interpreter,
            relative_path=relative,
            reasons=(str(exc),),
        )

    try:
        loader = read_elf_info(real)

        if loader.file_type not in (
            "shared_object", "executable"
        ):
            raise ValueError(
                "Invalid loader ELF type."
            )

        loader_dynamic = read_elf_dynamic(real)

        if loader_dynamic.interpreter is not None:
            raise ValueError(
                "Loader requires another interpreter."
            )

    except (OSError, ValueError) as exc:
        return InterpreterReport(
            InterpreterStatus.INVALID_ELF,
            interpreter,
            relative,
            real_relative,
            (str(exc),),
        )

    abi = compare_elf_abi(target, loader)

    status = {
        AbiStatus.COMPATIBLE:
            InterpreterStatus.VERIFIED,
        AbiStatus.INCOMPATIBLE:
            InterpreterStatus.INCOMPATIBLE,
        AbiStatus.UNKNOWN:
            InterpreterStatus.UNKNOWN_ABI,
    }[abi.status]

    return InterpreterReport(
        status,
        interpreter,
        relative,
        real_relative,
        abi.reasons,
    )
