"""Conservative recursive target library discovery."""

from collections import defaultdict, deque
from dataclasses import dataclass, asdict
from pathlib import Path
import re

from .inventory import scan_library_inventory
from .search_paths import (
    DEFAULT_SEARCH_PATHS,
    effective_search_paths,
    normalize_target_path,
    LibrarySearchPathError,
)
from .elf_info import read_elf_info
from .elf_dynamic import read_elf_dynamic
from .elf_abi import compare_elf_abi, AbiStatus


class DependencyResolutionError(ValueError):
    """Invalid dependency resolution request."""


@dataclass(frozen=True)
class ResolvedLibrary:
    name: str
    relative_path: str
    real_path: str
    required_by: str
    abi_status: str
    soname: str | None


@dataclass(frozen=True)
class DependencyIssue:
    name: str
    required_by: str
    reason: str


@dataclass(frozen=True)
class DependencyReport:
    libraries: tuple[ResolvedLibrary, ...]
    issues: tuple[DependencyIssue, ...]
    interpreter: str | None

    @property
    def successful(self):
        return not self.issues

    def to_dict(self):
        result = asdict(self)
        result["successful"] = self.successful
        return result


def resolve_dependencies(
    binary,
    sysroot,
    *,
    max_dependencies=512,
    strict_search=False,
    target_binary_path="/usr/bin/oscam",
    default_paths=DEFAULT_SEARCH_PATHS,
):
    """Discover dependencies without executing target code."""

    if (
        type(max_dependencies) is not int
        or max_dependencies <= 0
    ):
        raise DependencyResolutionError(
            "Invalid dependency limit."
        )

    if type(strict_search) is not bool:
        raise DependencyResolutionError(
            "Invalid strict search option."
        )

    if (
        not isinstance(target_binary_path, str)
        or not target_binary_path.startswith("/")
        or target_binary_path.endswith("/")
    ):
        raise DependencyResolutionError(
            "Invalid target binary path."
        )

    target_binary_path = (
        "/" + normalize_target_path(target_binary_path)
    )

    root = Path(sysroot).absolute()
    binary = Path(binary)

    inventory = scan_library_inventory(root)

    target = read_elf_info(binary)
    metadata = read_elf_dynamic(binary)

    if target.file_type not in (
        "executable", "shared_object"
    ):
        raise DependencyResolutionError(
            "Unsupported target ELF type."
        )

    if target.architecture == "unknown":
        raise DependencyResolutionError(
            "Unknown target architecture."
        )

    index = defaultdict(list)

    for item in inventory:
        if item.kind == "shared":
            index[item.name].append(item)

    queue = deque(
        (name, binary.name, metadata, target_binary_path)
        for name in metadata.needed
    )

    visited = set()
    inspected = set()
    resolved = []
    issues = []

    while queue:
        name, required_by, parent_metadata, object_path = (
            queue.popleft()
        )

        if name in visited:
            continue

        if len(visited) >= max_dependencies:
            raise DependencyResolutionError(
                "Dependency limit exceeded."
            )

        visited.add(name)

        if not re.fullmatch(
            r"[A-Za-z0-9_+.-]+", name
        ) or name in (".", ".."):
            issues.append(
                DependencyIssue(
                    name, required_by,
                    "unsafe_dependency_name",
                )
            )
            continue

        candidates = index.get(name, [])

        if strict_search:
            try:
                search_paths = effective_search_paths(
                    parent_metadata,
                    object_path,
                    default_paths=default_paths,
                )
            except LibrarySearchPathError:
                issues.append(
                    DependencyIssue(
                        name, required_by,
                        "unsupported_search_path",
                    )
                )
                continue

            selected = []

            for directory in search_paths:
                selected = [
                    item for item in candidates
                    if Path(item.relative_path).parent.as_posix()
                    == directory
                ]

                if selected:
                    break

            candidates = selected

        if not candidates:
            issues.append(
                DependencyIssue(
                    name, required_by, "missing"
                )
            )
            continue

        compatible = {}
        unknown_abi = False

        for item in candidates:
            try:
                candidate = root / item.relative_path
                real = candidate.resolve(strict=True)
                real_relative = real.relative_to(root)

                info = read_elf_info(real)

                if info.file_type != "shared_object":
                    continue

                abi = compare_elf_abi(target, info)

                if abi.status == AbiStatus.UNKNOWN:
                    unknown_abi = True
                    continue

                if abi.status != AbiStatus.COMPATIBLE:
                    continue

                dynamic = read_elf_dynamic(real)

                if not dynamic.dynamic:
                    continue

                if (
                    dynamic.soname is not None
                    and dynamic.soname != name
                ):
                    continue

                key = real_relative.as_posix()

                compatible.setdefault(
                    key, (item, dynamic)
                )

            except (OSError, ValueError, RuntimeError):
                continue

        if not compatible:
            reason = (
                "unknown_abi"
                if unknown_abi
                else "no_compatible_candidate"
            )

            issues.append(
                DependencyIssue(
                    name, required_by, reason
                )
            )
            continue

        if len(compatible) != 1:
            issues.append(
                DependencyIssue(
                    name, required_by,
                    "ambiguous_candidates",
                )
            )
            continue

        real_path, (item, dynamic) = next(
            iter(compatible.items())
        )

        resolved.append(
            ResolvedLibrary(
                name=name,
                relative_path=item.relative_path,
                real_path=real_path,
                required_by=required_by,
                abi_status="compatible",
                soname=dynamic.soname,
            )
        )

        if real_path not in inspected:
            inspected.add(real_path)

            queue.extend(
                (
                    dependency,
                    name,
                    dynamic,
                    "/" + item.relative_path,
                )
                for dependency in dynamic.needed
            )

    return DependencyReport(
        libraries=tuple(resolved),
        issues=tuple(issues),
        interpreter=metadata.interpreter,
    )
