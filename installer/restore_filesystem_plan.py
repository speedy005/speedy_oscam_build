"""Read-only filesystem planning for standalone restore."""

from dataclasses import dataclass
from pathlib import Path

import os
import stat


class RestoreFilesystemPlanError(ValueError):
    """Unsafe or unavailable restore filesystem layout."""


@dataclass(frozen=True)
class RestoreFilesystemScope:
    scope: str
    target: Path
    staging_parent: Path
    device: int
    available_bytes: int


@dataclass(frozen=True)
class RestoreFilesystemPlan:
    program: RestoreFilesystemScope
    runtime: RestoreFilesystemScope
    control: Path
    separate_filesystems: bool
    preparation_only: bool = True
    directories_created: bool = False
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreFilesystemPlanError(message)


def _directory(path):
    _require(
        isinstance(path, Path)
        and path.is_absolute()
        and path != Path("/")
        and ".." not in path.parts,
        "Absolute non-root directory required.",
    )

    _require(
        path.resolve(strict=True) == path,
        "Symbolic or noncanonical directory rejected.",
    )

    info = path.lstat()

    _require(
        stat.S_ISDIR(info.st_mode),
        "Directory required.",
    )

    return info


def _identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
    )


def _overlaps(left, right):
    return (
        left == right
        or left in right.parents
        or right in left.parents
    )


def _scope(name, target, parent):
    target_info = _directory(target)
    parent_info = _directory(parent)

    _require(
        target.parent == parent,
        "Staging parent must be the target parent.",
    )

    _require(
        target_info.st_dev == parent_info.st_dev,
        "Target and staging filesystem mismatch.",
    )

    space = os.statvfs(parent)

    available = (
        space.f_bavail * space.f_frsize
    )

    _require(
        available >= 0,
        "Invalid available storage.",
    )

    _require(
        _identity(_directory(target))
        == _identity(target_info)
        and _identity(_directory(parent))
        == _identity(parent_info),
        "Restore filesystem identity changed.",
    )

    return RestoreFilesystemScope(
        scope=name,
        target=target,
        staging_parent=parent,
        device=target_info.st_dev,
        available_bytes=available,
    )


def prepare_restore_filesystem_plan(
    program_root,
    runtime_root,
    control_root,
):
    """Inspect filesystem placement without creating files."""

    try:
        roots = (
            program_root,
            runtime_root,
            control_root,
        )

        identities = tuple(
            _identity(_directory(root))
            for root in roots
        )

        for index, left in enumerate(roots):
            for right in roots[index + 1:]:
                _require(
                    not _overlaps(left, right),
                    "Restore roots overlap.",
                )

        control_info = _directory(control_root)

        _require(
            control_info.st_uid == os.geteuid()
            and stat.S_IMODE(
                control_info.st_mode
            ) == 0o700,
            "Private restore control required.",
        )

        program = _scope(
            "program",
            program_root,
            program_root.parent,
        )

        runtime = _scope(
            "runtime",
            runtime_root,
            runtime_root.parent,
        )

        _require(
            tuple(
                _identity(_directory(root))
                for root in roots
            ) == identities,
            "Restore root identity changed.",
        )

        return RestoreFilesystemPlan(
            program=program,
            runtime=runtime,
            control=control_root,
            separate_filesystems=(
                program.device != runtime.device
            ),
        )

    except RestoreFilesystemPlanError:
        raise

    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        RuntimeError,
    ) as exc:
        raise RestoreFilesystemPlanError(
            "Cannot prepare restore filesystem plan."
        ) from exc
