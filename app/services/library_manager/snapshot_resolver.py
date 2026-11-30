"""Resolve target dependencies using verified ELF snapshots."""

from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
import re

from .elf_snapshot import (
    ElfSnapshot,
    inspect_elf_snapshot,
)
from .search_paths import (
    DEFAULT_SEARCH_PATHS,
    effective_search_paths,
    interpreter_relative_path,
    normalize_target_path,
)


class SnapshotResolutionError(ValueError):
    """Unsafe or incomplete dependency resolution."""


@dataclass(frozen=True)
class SnapshotDependency:
    name: str
    required_by: str
    snapshot: ElfSnapshot = field(repr=False)

    def to_dict(self):
        return {
            "name": self.name,
            "required_by": self.required_by,
            "snapshot": self.snapshot.to_dict(),
        }


@dataclass(frozen=True)
class SnapshotResolution:
    binary: ElfSnapshot = field(repr=False)
    libraries: tuple[SnapshotDependency, ...]
    interpreter: ElfSnapshot | None = field(repr=False)
    total_bytes: int

    def to_dict(self):
        return {
            "binary": self.binary.to_dict(),
            "libraries": [
                item.to_dict()
                for item in self.libraries
            ],
            "interpreter": (
                self.interpreter.to_dict()
                if self.interpreter is not None
                else None
            ),
            "total_bytes": self.total_bytes,
            "successful": True,
        }


def resolve_elf_snapshots(
    binary,
    sysroot,
    *,
    target_binary_path="/usr/bin/oscam",
    default_paths=DEFAULT_SEARCH_PATHS,
    max_dependencies=512,
    max_file_bytes=128 * 1024**2,
    max_total_bytes=512 * 1024**2,
):
    """Resolve a conservative target-only dependency graph."""

    for limit in (
        max_dependencies,
        max_file_bytes,
        max_total_bytes,
    ):
        if type(limit) is not int or limit <= 0:
            raise SnapshotResolutionError(
                "Invalid resolution limit."
            )

    if (
        not isinstance(target_binary_path, str)
        or not target_binary_path.startswith("/")
        or target_binary_path.endswith("/")
    ):
        raise SnapshotResolutionError(
            "Invalid target binary path."
        )

    normalized = normalize_target_path(
        target_binary_path
    )

    if normalized == ".":
        raise SnapshotResolutionError(
            "Invalid target binary path."
        )

    target_binary_path = "/" + normalized
    binary = Path(binary).absolute()

    if binary.is_symlink():
        raise SnapshotResolutionError(
            "Binary symlink is not permitted."
        )

    target = inspect_elf_snapshot(
        binary.parent,
        binary.name,
        role="binary",
        max_bytes=min(
            max_file_bytes, max_total_bytes
        ),
    )

    total_bytes = target.file.size_bytes
    loader = None
    libraries = []
    selected = {}
    inspected = set()
    contexts = set()

    def capture(relative, role):
        remaining = max_total_bytes - total_bytes

        if remaining <= 0:
            raise SnapshotResolutionError(
                "Total byte limit exceeded."
            )

        result = inspect_elf_snapshot(
            sysroot,
            relative,
            target=target.elf,
            role=role,
            max_bytes=min(
                max_file_bytes, remaining
            ),
        )

        if not result.compatible:
            raise SnapshotResolutionError(
                "Incompatible or unknown ABI: "
                + relative
            )

        return result

    queue = deque()

    def enqueue(snapshot, object_path):
        if (
            snapshot.dynamic.rpath is not None
            and snapshot.dynamic.runpath is None
        ):
            raise SnapshotResolutionError(
                "Inherited RPATH is not supported."
            )

        paths = effective_search_paths(
            snapshot.dynamic,
            object_path,
            default_paths=default_paths,
        )

        queue.extend(
            (name, object_path, paths)
            for name in snapshot.dynamic.needed
        )

    enqueue(target, target_binary_path)

    if target.dynamic.interpreter is not None:
        relative = interpreter_relative_path(
            target.dynamic.interpreter
        )

        loader = capture(relative, "interpreter")
        total_bytes += loader.file.size_bytes

        enqueue(loader, "/" + relative)

    while queue:
        name, required_by, paths = queue.popleft()

        if (
            not re.fullmatch(
                r"[A-Za-z0-9_+.-]+", name
            )
            or name in (".", "..")
        ):
            raise SnapshotResolutionError(
                "Unsafe dependency name: " + name
            )

        context = (name, paths)

        if context in contexts:
            continue

        if len(contexts) >= max_dependencies:
            raise SnapshotResolutionError(
                "Dependency context limit exceeded."
            )

        contexts.add(context)

        found = None

        for directory in paths:
            relative = (
                name if directory == "."
                else directory + "/" + name
            )

            try:
                found = capture(
                    relative, "library"
                )
            except FileNotFoundError:
                continue

            break

        if found is None:
            raise SnapshotResolutionError(
                "Missing dependency: " + name
                + " required by " + required_by
            )

        if (
            found.dynamic.soname is not None
            and found.dynamic.soname != name
        ):
            raise SnapshotResolutionError(
                "SONAME mismatch: " + name
            )

        key = (
            found.file.real_path,
            found.file.sha256,
        )

        if name in selected:
            if selected[name] != key:
                raise SnapshotResolutionError(
                    "Conflicting dependency: " + name
                )

            continue

        selected[name] = key
        total_bytes += found.file.size_bytes

        if total_bytes > max_total_bytes:
            raise SnapshotResolutionError(
                "Total byte limit exceeded."
            )

        libraries.append(
            SnapshotDependency(
                name=name,
                required_by=required_by,
                snapshot=found,
            )
        )

        object_path = "/" + found.file.requested_path

        visit = (key, object_path)

        if visit not in inspected:
            inspected.add(visit)
            enqueue(found, object_path)

    return SnapshotResolution(
        binary=target,
        libraries=tuple(libraries),
        interpreter=loader,
        total_bytes=total_bytes,
    )
