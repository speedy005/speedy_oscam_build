"""Independent verified toolchain backup restoration."""

import os
import shutil
import tempfile

from dataclasses import dataclass
from pathlib import Path

from .operation_scope import toolchain_operation

from .backup_storage import (
    read_backup_record,
    create_toolchain_backup,
    validate_directory,
    validate_tree,
    ToolchainBackupError,
)

from .backup_integrity import (
    RESERVED_FILES,
    snapshot_tree,
    snapshot_digest,
)

from .backup_manifest import verify_backup_integrity


class ToolchainRestoreError(ValueError):
    pass


@dataclass(frozen=True)
class RestoreResult:
    backup_id: str
    toolchain_id: str
    version: str | None
    directory: str
    restored: bool
    replaced_existing: bool
    previous_backup_id: str | None = None


def restore_toolchain_backup(
    toolchain_root,
    backup_root,
    backup_id,
    *,
    confirmed=False,
):
    """Restore a verified backup under the operation lock."""

    if confirmed is not True:
        raise ToolchainRestoreError(
            "Explicit restoration confirmation required."
        )

    with toolchain_operation(toolchain_root, create_root=True):
        return _restore_locked(
            toolchain_root,
            backup_root,
            backup_id,
        )


def _restore_locked(
    toolchain_root,
    backup_root,
    backup_id,
):
    record = read_backup_record(
        backup_root, backup_id
    )

    if record.toolchain_id.casefold() == "native":
        raise ToolchainRestoreError(
            "Native toolchain is protected."
        )

    verification = verify_backup_integrity(
        backup_root, backup_id
    )

    expected_digest = verification["tree_sha256"]

    source = Path(record.directory)
    root = Path(toolchain_root)

    source_resolved = source.resolve(strict=True)
    root_resolved = root.resolve(strict=False)

    target_resolved = root_resolved / record.toolchain_id

    if (
        source_resolved == target_resolved
        or source_resolved.is_relative_to(target_resolved)
        or target_resolved.is_relative_to(source_resolved)
        or root_resolved.is_relative_to(source_resolved)
    ):
        raise ToolchainRestoreError(
            "Overlapping restoration directories."
        )

    root.mkdir(parents=True, exist_ok=True)
    validate_directory(root)

    target = root / record.toolchain_id

    if target.is_symlink():
        raise ToolchainRestoreError(
            "Unsafe restoration target."
        )

    if target.exists() and not target.is_dir():
        raise ToolchainRestoreError(
            "Restoration target is not a directory."
        )

    existing = target.exists()

    work = Path(tempfile.mkdtemp(
        prefix=".toolchain-restore-",
        dir=root,
    ))

    staged = work / "restored"
    previous = work / "previous-installation"

    preserve_work = False
    old_moved = False
    previous_backup_id = None

    def ignore_records(directory, names):
        if Path(directory) == source:
            return set(names) & RESERVED_FILES

        return set()

    try:
        shutil.copytree(
            source,
            staged,
            symlinks=True,
            copy_function=shutil.copy2,
            ignore=ignore_records,
        )

        validate_tree(staged)

        staged_digest = snapshot_digest(
            snapshot_tree(staged)
        )

        if staged_digest != expected_digest:
            raise ToolchainRestoreError(
                "Restoration copy failed integrity check."
            )

        current = verify_backup_integrity(
            backup_root, backup_id
        )

        if current["tree_sha256"] != expected_digest:
            raise ToolchainRestoreError(
                "Backup changed during restoration."
            )

        if read_backup_record(
            backup_root, backup_id
        ) != record:
            raise ToolchainRestoreError(
                "Backup record changed during restoration."
            )

        if existing:
            previous_backup = create_toolchain_backup(
                root,
                backup_root,
                record.toolchain_id,
            )

            previous_verification = verify_backup_integrity(
                backup_root,
                previous_backup.backup_id,
            )

            current_digest = snapshot_digest(
                snapshot_tree(target)
            )

            if (
                previous_verification["tree_sha256"]
                != current_digest
            ):
                raise ToolchainRestoreError(
                    "Current installation changed after backup."
                )

            previous_backup_id = previous_backup.backup_id

        try:
            if existing:
                os.replace(target, previous)
                old_moved = True

            os.replace(staged, target)

        except Exception:
            if old_moved:
                if target.exists() or target.is_symlink():
                    preserve_work = True

                    raise ToolchainRestoreError(
                        "Restoration target unexpectedly occupied. "
                        f"Previous installation preserved at: {previous}"
                    )

                try:
                    os.replace(previous, target)

                except OSError as exc:
                    preserve_work = True

                    raise ToolchainRestoreError(
                        "Rollback failed. "
                        f"Previous installation preserved at: {previous}"
                    ) from exc

            raise

        return RestoreResult(
            backup_id=backup_id,
            toolchain_id=record.toolchain_id,
            version=record.version,
            directory=str(target),
            restored=True,
            replaced_existing=existing,
            previous_backup_id=previous_backup_id,
        )

    finally:
        if not preserve_work:
            shutil.rmtree(work, ignore_errors=True)
