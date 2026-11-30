"""S3-compatible patch discovery and safe preflight checks."""

from __future__ import annotations

import hashlib
import re
import os
import stat
import subprocess
from dataclasses import dataclass, asdict
from pathlib import Path
from fnmatch import fnmatchcase

from .parser import PatchFormatError, parse_patch_structure
from .binary import (
    BinaryPatchError,
    BinarySectionInfo,
    validate_binary_sections,
)


class PatchManagerError(Exception):
    """A patch cannot be safely prepared or applied."""


@dataclass(frozen=True)
class PatchInfo:
    name: str
    path: Path
    binary: bool


@dataclass(frozen=True)
class PatchExecutionPlan:
    """Validated patch data and execution parameters."""

    name: str
    workspace: Path
    data: bytes
    strip: int
    binary: bool
    original_sha256: str = ""
    normalized_lines: tuple[int, ...] = ()
    binary_sections: tuple[BinarySectionInfo, ...] = ()

    def command(self, *, dry_run: bool = True) -> list[str]:
        if self.binary:
            command = ["git", "apply"]

            if dry_run:
                command.append("--check")

            return command + [f"-p{self.strip}", "-"]

        command = ["patch"]

        if dry_run:
            command.append("--dry-run")

        return command + [
            "--batch",
            "--forward",
            f"-p{self.strip}",
        ]


MAX_PATCH_BYTES = 64 * 1024 * 1024


def _open_patch_file(path: Path) -> int:
    """Open a patch without following symlinks in its path."""
    absolute = Path(path).absolute()

    if ".." in absolute.parts or not absolute.name:
        raise PatchManagerError("Unsafe patch file path.")

    directory_flags = (
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC
    )

    directory_fd = os.open("/", directory_flags)

    try:
        for part in absolute.parts[1:-1]:
            next_fd = os.open(
                part,
                directory_flags,
                dir_fd=directory_fd,
            )

            os.close(directory_fd)
            directory_fd = next_fd

        return os.open(
            absolute.name,
            os.O_RDONLY
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | os.O_CLOEXEC,
            dir_fd=directory_fd,
        )
    finally:
        os.close(directory_fd)


def _read_patch_bytes(path: Path) -> bytes:
    """Read a bounded regular patch file without following symlinks."""
    try:
        fd = _open_patch_file(path)

        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())

            if not stat.S_ISREG(before.st_mode):
                raise PatchManagerError(
                    "Patch must be a regular file."
                )

            if before.st_nlink != 1:
                raise PatchManagerError(
                    "Hardlinked patch file rejected."
                )

            if before.st_size > MAX_PATCH_BYTES:
                raise PatchManagerError(
                    "Patch exceeds maximum file size."
                )

            data = stream.read(MAX_PATCH_BYTES + 1)

            if len(data) > MAX_PATCH_BYTES:
                raise PatchManagerError(
                    "Patch exceeds maximum file size."
                )

            after = os.fstat(stream.fileno())

            if (
                before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
                or len(data) != after.st_size
            ):
                raise PatchManagerError(
                    "Patch changed while being read."
                )

            return data

    except OSError as exc:
        raise PatchManagerError(
            f"Cannot safely read patch: {path.name}"
        ) from exc


def discover_patches(patch_dir: Path) -> list[PatchInfo]:
    """Discover local .patch files in deterministic name order."""
    directory = Path(patch_dir)

    if not directory.is_dir() or directory.is_symlink():
        raise PatchManagerError("Invalid patch directory.")

    patches = []

    for path in sorted(directory.glob("*.patch"), key=lambda p: p.name):
        if path.is_symlink() or not path.is_file():
            raise PatchManagerError(f"Unsafe patch file: {path.name}")

        data = _read_patch_bytes(path)

        if not data:
            # S3 includes an empty no.patch placeholder.
            continue

        patches.append(
            PatchInfo(
                name=path.name,
                path=path,
                binary=b"GIT binary patch" in data,
            )
        )

    return patches


def select_patches(
    patches: list[PatchInfo],
    pattern: str = "*",
) -> list[PatchInfo]:
    """Select local patches using an S3-compatible filename filter."""
    if (
        not pattern
        or "/" in pattern
        or chr(92) in pattern
        or ".." in pattern
        or any(ord(char) < 32 for char in pattern)
    ):
        raise PatchManagerError("Invalid patch filter.")

    if not pattern.endswith(".patch"):
        pattern += ".patch"

    return sorted(
        (
            patch for patch in patches
            if fnmatchcase(patch.name, pattern)
        ),
        key=lambda patch: patch.name,
    )


def _validate_workspace_target(
    workspace: Path,
    candidate: str,
    strip: int,
) -> None:
    """Reject unsafe targets and symbolic links."""
    relative = Path(candidate)

    if relative.is_absolute() or ".." in relative.parts:
        raise PatchManagerError("Unsafe patch target path.")

    parts = relative.parts[strip:]

    if not parts:
        raise PatchManagerError("Empty patch target path.")

    if any(
        part.casefold() in {
            ".git", ".svn", ".hg",
            ".speedy-patched.json",
        }
        for part in parts
    ):
        raise PatchManagerError(
            f"Protected repository metadata: {candidate}"
        )

    current = workspace

    for index, part in enumerate(parts):
        current = current / part

        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise PatchManagerError(
                f"Cannot inspect patch target: {candidate}"
            ) from exc

        if stat.S_ISLNK(info.st_mode):
            raise PatchManagerError(
                f"Symbolic link in patch target: {candidate}"
            )

        if index < len(parts) - 1:
            if not stat.S_ISDIR(info.st_mode):
                raise PatchManagerError(
                    f"Invalid patch parent: {candidate}"
                )
        else:
            if not stat.S_ISREG(info.st_mode):
                raise PatchManagerError(
                    f"Non-regular patch target: {candidate}"
                )

            if info.st_nlink > 1:
                raise PatchManagerError(
                    f"Hardlink in patch target: {candidate}"
                )

    if not current.resolve().is_relative_to(
        workspace.resolve()
    ):
        raise PatchManagerError(
            "Patch target outside workspace."
        )


def _patch_metadata(data: bytes) -> tuple[str, ...]:
    """Return structural metadata without unified diff hunk content."""
    try:
        return parse_patch_structure(data).metadata_lines
    except PatchFormatError as exc:
        raise PatchManagerError(str(exc)) from exc


def detect_strip_level(
    patch: PatchInfo,
    workspace: Path,
    *,
    patch_data: bytes | None = None,
) -> int:
    """Choose S3-compatible -p0 or -p1 based on existing paths."""
    if patch_data is None:
        patch_data = _read_patch_bytes(patch.path)

    metadata = _patch_metadata(patch_data)

    candidates = []

    for line in metadata:
        if not line.startswith(("--- ", "+++ ")):
            continue

        value = line[4:].split("\t", 1)[0]

        if (
            not value
            or '"' in value
            or chr(92) in value
            or any(char.isspace() for char in value)
            or any(ord(char) < 32 for char in value)
        ):
            raise PatchManagerError(
                "Unsupported patch target path format."
            )

        if value == "/dev/null":
            continue

        candidates.append(value)

    root = Path(workspace)

    # Validate every target before selecting a strip level.
    for candidate in candidates:
        relative = Path(candidate)

        if relative.is_absolute() or ".." in relative.parts:
            raise PatchManagerError("Unsafe patch target path.")

    strip = 1

    for candidate in candidates:
        if (root / candidate).exists():
            strip = 0
            break

    for candidate in candidates:
        _validate_workspace_target(
            root,
            candidate,
            strip,
        )

    return strip


def _validate_git_metadata(
    data: bytes,
    workspace: Path,
    strip: int,
) -> None:
    """Validate Git metadata paths before invoking patch tools."""
    prefixes = (
        "rename from ",
        "rename to ",
        "copy from ",
        "copy to ",
    )

    for line in _patch_metadata(data):
        if line.startswith("diff --git "):
            paths = line[len("diff --git "):].split()

            if len(paths) != 2:
                raise PatchManagerError(
                    "Unsupported Git patch path format."
                )

            for candidate in paths:
                if '"' in candidate or chr(92) in candidate:
                    raise PatchManagerError(
                        "Unsupported escaped Git patch path."
                    )

                _validate_workspace_target(
                    workspace, candidate, strip
                )

        for prefix in prefixes:
            if line.startswith(prefix):
                candidate = line[len(prefix):]

                if (
                    not candidate
                    or '"' in candidate
                    or chr(92) in candidate
                ):
                    raise PatchManagerError(
                        "Unsupported Git metadata path."
                    )

                _validate_workspace_target(
                    workspace, candidate, 0
                )


ALLOWED_GIT_FILE_MODES = frozenset({
    "100644",
    "100755",
})


def _validate_git_modes(
    metadata: tuple[str, ...],
) -> None:
    """Reject unsupported Git file types and modes."""

    prefixes = (
        "new file mode ",
        "deleted file mode ",
        "old mode ",
        "new mode ",
    )

    for line in metadata:
        mode = None

        for prefix in prefixes:
            if line.startswith(prefix):
                mode = line[len(prefix):]
                break

        if line.startswith("index "):
            match = re.fullmatch(
                r"index [0-9a-fA-F]+"
                r"[.][.][0-9a-fA-F]+"
                r"(?: ([0-9]{6}))?",
                line,
            )

            if match is None:
                raise PatchManagerError(
                    "Invalid Git index metadata."
                )

            mode = match.group(1)

        if mode is None:
            continue

        if mode not in ALLOWED_GIT_FILE_MODES:
            raise PatchManagerError(
                f"Unsupported Git file mode: {mode}"
            )


def prepare_patch(
    patch: PatchInfo,
    workspace: Path,
) -> PatchExecutionPlan:
    """Prepare validated patch data without starting a process."""
    root = Path(workspace)

    if not root.is_dir() or root.is_symlink():
        raise PatchManagerError("Invalid workspace.")

    original_data = _read_patch_bytes(patch.path)

    try:
        structure = parse_patch_structure(original_data)
    except PatchFormatError as exc:
        raise PatchManagerError(str(exc)) from exc

    patch_data = structure.normalized_data
    metadata = structure.metadata_lines

    _validate_git_modes(metadata)

    strip = detect_strip_level(
        patch, root, patch_data=patch_data
    )

    try:
        _validate_git_metadata(patch_data, root, strip)
    except UnicodeError as exc:
        raise PatchManagerError(
            "Unsupported patch encoding."
        ) from exc

    try:
        binary_sections = validate_binary_sections(metadata)
    except BinaryPatchError as exc:
        raise PatchManagerError(
            f"Invalid binary patch: {exc}"
        ) from exc

    binary = bool(binary_sections)

    return PatchExecutionPlan(
        name=patch.name,
        workspace=root,
        data=patch_data,
        strip=strip,
        binary=binary,
        original_sha256=hashlib.sha256(
            original_data
        ).hexdigest(),
        normalized_lines=structure.normalized_lines,
        binary_sections=binary_sections,
    )


def describe_patch_plan(
    plan: PatchExecutionPlan,
) -> dict[str, object]:
    """Return JSON-compatible patch preparation metadata."""
    return {
        "name": plan.name,
        "type": "binary" if plan.binary else "text",
        "strip_level": plan.strip,
        "size_bytes": len(plan.data),
        "sha256": hashlib.sha256(plan.data).hexdigest(),
        "original_sha256": (
            plan.original_sha256
            or hashlib.sha256(plan.data).hexdigest()
        ),
        "execution_sha256": hashlib.sha256(
            plan.data
        ).hexdigest(),
        "normalized": bool(plan.normalized_lines),
        "normalized_lines": list(plan.normalized_lines),
        "normalization_count": len(plan.normalized_lines),
        "binary_section_count": len(plan.binary_sections),
        "binary_block_count": sum(
            1 + int(section.reverse is not None)
            for section in plan.binary_sections
        ),
        "binary_sections": [
            asdict(section)
            for section in plan.binary_sections
        ],
        "status": "prepared",
    }


def check_patch(
    patch: PatchInfo,
    workspace: Path,
    *,
    timeout_seconds: float = 30.0,
) -> int:
    """Check whether a patch can apply without modifying files."""
    plan = prepare_patch(patch, workspace)

    root = plan.workspace
    patch_data = plan.data
    strip = plan.strip
    command = plan.command(dry_run=True)

    try:
        result = subprocess.run(
            command,
            cwd=root,
            input=patch_data,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PatchManagerError(
            f"Patch check failed for {patch.name}: {exc}"
        ) from exc

    if result.returncode != 0:
        raise PatchManagerError(
            f"Patch rejected: {patch.name}: "
            f"{(result.stderr or result.stdout).decode('utf-8', errors='replace').strip()}"
        )

    return strip
