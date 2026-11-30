"""Non-destructive planning of standalone restore exchanges."""

from dataclasses import dataclass
from pathlib import PurePosixPath

from installer.backup_inventory import (
    inspect_backup_inventory,
    BackupInventoryError,
    _excluded,
)

from installer.backup_manifest import (
    prepare_backup_manifest,
    BackupManifestError,
)


class RestoreExchangePlanError(ValueError):
    """Restore exchange cannot safely be planned."""


@dataclass(frozen=True)
class RestoreExchangeAction:
    scope: str
    path: str
    operation: str
    previous_kind: str | None
    restored_kind: str | None


@dataclass(frozen=True)
class RestoreExchangePlan:
    actions: tuple[RestoreExchangeAction, ...]
    preserved: tuple[str, ...]
    current_sha256: str
    restored_sha256: str
    create_count: int
    replace_count: int
    remove_count: int
    unchanged_count: int
    preparation_only: bool = True
    restore_authorized: bool = False
    rollback_performed: bool = False
    production_modified: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreExchangePlanError(message)


def _signature(entry):
    return (
        entry.kind,
        entry.size,
        entry.mode,
        entry.sha256,
        entry.link_target,
    )


def _key(entry):
    return entry.scope, entry.relative_path


def _overlaps(left, right):
    return (
        left == right
        or left in right.parents
        or right in left.parents
    )


def plan_restore_exchange(
    program_root,
    runtime_root,
    restored_program,
    restored_runtime,
):
    """Compare verified content without modifying either tree."""

    roots = (
        program_root,
        runtime_root,
        restored_program,
        restored_runtime,
    )

    try:
        for index, root in enumerate(roots):
            for other in roots[index + 1:]:
                _require(
                    not _overlaps(root, other),
                    "Restore exchange roots overlap.",
                )

        before = inspect_backup_inventory(
            program_root,
            runtime_root,
        )

        current = prepare_backup_manifest(
            program_root,
            runtime_root,
        )

        restored = prepare_backup_manifest(
            restored_program,
            restored_runtime,
        )

        _require(
            not restored.excluded,
            "Restored tree contains excluded entries.",
        )

        old = {
            _key(entry): entry
            for entry in current.entries
        }

        new = {
            _key(entry): entry
            for entry in restored.entries
        }

        preserved = set(before.excluded)

        # Protect control paths even when currently absent.
        preserved.update({
            "runtime/.speedy-build-station.lock",
            "runtime/.speedy-runtime-state",
            "program/.venv",
            "program/.git",
            "program/full-backup-archives",
            "runtime/full-backup-archives",
        })

        protected = {}

        for value in preserved:
            scope, path = value.split("/", 1)
            protected.setdefault(scope, []).append(
                PurePosixPath(path)
            )

        actions = []

        for scope, path in sorted(old.keys() | new.keys()):
            previous = old.get((scope, path))
            target = new.get((scope, path))

            if previous is None:
                operation = "create"

            elif target is None:
                operation = "remove"

            elif _signature(previous) != _signature(target):
                operation = "replace"

            else:
                operation = "unchanged"

            relative = PurePosixPath(path)

            if target is not None:
                _require(
                    not _excluded(
                        scope,
                        relative.parts,
                        target.kind == "directory",
                    ),
                    "Restore targets an excluded path.",
                )

            if operation != "unchanged":
                for item in protected.get(scope, ()):
                    if not _overlaps(relative, item):
                        continue

                    # A directory retained as a directory
                    # may contain preserved children.
                    retained_directory = (
                        relative in item.parents
                        and previous is not None
                        and target is not None
                        and previous.kind == "directory"
                        and target.kind == "directory"
                    )

                    _require(
                        retained_directory,
                        "Restore conflicts with preserved data.",
                    )

            actions.append(
                RestoreExchangeAction(
                    scope=scope,
                    path=path,
                    operation=operation,
                    previous_kind=(
                        previous.kind
                        if previous is not None else None
                    ),
                    restored_kind=(
                        target.kind
                        if target is not None else None
                    ),
                )
            )

        _require(
            inspect_backup_inventory(
                program_root,
                runtime_root,
            ) == before,
            "Current inventory changed.",
        )

        _require(
            prepare_backup_manifest(
                program_root,
                runtime_root,
            ) == current,
            "Current content changed.",
        )

        _require(
            prepare_backup_manifest(
                restored_program,
                restored_runtime,
            ) == restored,
            "Restored content changed.",
        )

        counts = {
            operation: sum(
                action.operation == operation
                for action in actions
            )
            for operation in (
                "create", "replace", "remove", "unchanged"
            )
        }

        return RestoreExchangePlan(
            actions=tuple(actions),
            preserved=tuple(sorted(preserved)),
            current_sha256=current.sha256,
            restored_sha256=restored.sha256,
            create_count=counts["create"],
            replace_count=counts["replace"],
            remove_count=counts["remove"],
            unchanged_count=counts["unchanged"],
        )

    except RestoreExchangePlanError:
        raise

    except (
        BackupInventoryError,
        BackupManifestError,
        OSError,
        ValueError,
        RuntimeError,
        TypeError,
        AttributeError,
    ) as exc:
        raise RestoreExchangePlanError(
            "Restore exchange planning failed."
        ) from exc
