"""Group nested restore actions into top-level exchanges."""

from dataclasses import dataclass
from pathlib import PurePosixPath

from installer.restore_mount_guard import (
    require_unmounted_exchange,
)

from installer.backup_manifest import (
    prepare_backup_manifest,
)

from installer.restore_exchange_plan import (
    plan_restore_exchange,
)


class RestoreGroupedExchangeError(ValueError):
    """Unsafe or unsupported grouped exchange."""


@dataclass(frozen=True)
class GroupedExchangeAction:
    scope: str
    path: str
    operation: str


def prepare_grouped_exchange(
    program,
    runtime,
    restored_program,
    restored_runtime,
):
    roots = (
        program,
        runtime,
        restored_program,
        restored_runtime,
    )

    plan = plan_restore_exchange(*roots)

    current = prepare_backup_manifest(
        program, runtime
    )

    restored = prepare_backup_manifest(
        restored_program, restored_runtime
    )

    if (
        current.sha256 != plan.current_sha256
        or restored.sha256 != plan.restored_sha256
    ):
        raise RestoreGroupedExchangeError(
            "Exchange manifest changed."
        )

    old = {
        (entry.scope, entry.relative_path): entry
        for entry in current.entries
    }

    new = {
        (entry.scope, entry.relative_path): entry
        for entry in restored.entries
    }

    changed = {
        (
            action.scope,
            PurePosixPath(action.path).parts[0],
        )
        for action in plan.actions
        if action.operation != "unchanged"
    }

    protected = set()

    for exclusion in plan.preserved:
        scope, relative = exclusion.split("/", 1)

        protected.add(
            (
                scope,
                PurePosixPath(relative).parts[0],
            )
        )

    actions = []

    for scope, name in sorted(changed):
        key = (scope, name)

        if key in protected:
            raise RestoreGroupedExchangeError(
                "Grouped exchange contains protected content."
            )

        target_root, incoming_root = (
            (program, restored_program)
            if scope == "program"
            else (runtime, restored_runtime)
        )

        require_unmounted_exchange(
            target_root, name
        )

        require_unmounted_exchange(
            incoming_root, name
        )

        previous = old.get(key)
        replacement = new.get(key)

        if previous is None and replacement is None:
            raise RestoreGroupedExchangeError(
                "Missing grouped exchange root."
            )

        if previous is None:
            operation = "create"

        elif replacement is None:
            operation = "remove"

        else:
            operation = "replace"

        actions.append(
            GroupedExchangeAction(
                scope=scope,
                path=name,
                operation=operation,
            )
        )

    if (
        prepare_backup_manifest(program, runtime)
        != current
        or prepare_backup_manifest(
            restored_program, restored_runtime
        ) != restored
    ):
        raise RestoreGroupedExchangeError(
            "Grouped exchange inventory changed."
        )

    return tuple(actions)
