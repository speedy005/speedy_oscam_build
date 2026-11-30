"""Thread-local nested workspace operation scope."""

from contextlib import contextmanager
from pathlib import Path
from threading import local
import os

from .workspace_lock import lock_workspace
from .transaction import (
    PatchTransactionError,
    _validate_workspace_path,
    require_registered_staging,
)

_state = local()


class WorkspaceExchangePublishedError(PatchTransactionError):
    """Exchange occurred, but the operation reported an error."""


class WorkspaceExchangeUncertainError(PatchTransactionError):
    """Workspace exchange state could not be verified."""


def _identity(root):
    info = root.stat()
    parent = root.parent.stat()

    return (
        parent.st_dev,
        parent.st_ino,
        info.st_dev,
        info.st_ino,
    )


@contextmanager
def workspace_operation_scope(workspace):
    """Reuse an outer workspace lock in the owning thread only."""

    root = _validate_workspace_path(Path(workspace))

    pid = os.getpid()
    active = getattr(_state, "active", None)

    if getattr(_state, "pid", None) != pid or active is None:
        active = {}
        _state.active = active
        _state.pid = pid

    key = str(root)

    if key in active:
        if active[key] is None:
            raise WorkspaceExchangeUncertainError(
                "Workspace exchange state is uncertain."
            )

        if _identity(root) != active[key]:
            raise PatchTransactionError(
                "Workspace identity changed during operation."
            )

        yield root
        return

    with lock_workspace(root) as locked:
        active[key] = _identity(locked)

        try:
            yield locked
        finally:
            active.pop(key, None)



def exchange_scoped_workspace(workspace, staged):
    """Exchange verified directories under an owned workspace lock."""

    from .workspace_exchange import exchange_workspaces

    root = _validate_workspace_path(Path(workspace))
    candidate = _validate_workspace_path(Path(staged))

    active = getattr(_state, "active", None)
    key = str(root)

    if (
        getattr(_state, "pid", None) != os.getpid()
        or active is None
        or key not in active
    ):
        raise PatchTransactionError(
            "Workspace exchange requires an owned operation scope."
        )

    if active[key] is None:
        raise WorkspaceExchangeUncertainError(
            "Workspace exchange state is uncertain."
        )

    original_identity = _identity(root)

    if original_identity != active[key]:
        raise PatchTransactionError(
            "Workspace identity changed before exchange."
        )

    sibling = root.parent == candidate.parent

    managed_staging = (
        candidate.name == "workspace"
        and candidate.parent.parent == root.parent
        and candidate.parent.name.startswith(
            ".patch-transaction-"
        )
    )

    if (
        root == candidate
        or root.is_relative_to(candidate)
        or candidate.is_relative_to(root)
        or not (sibling or managed_staging)
    ):
        raise PatchTransactionError(
            "Invalid workspace exchange layout."
        )

    if str(candidate) in active:
        raise PatchTransactionError(
            "Exchange candidate has an active operation scope."
        )

    with lock_workspace(candidate):
        if _identity(root) != original_identity:
            raise PatchTransactionError(
                "Workspace identity changed before exchange."
            )

        if managed_staging:
            require_registered_staging(root, candidate)

        candidate_identity = _identity(candidate)

        if (
            candidate_identity[2] != original_identity[2]
            or candidate_identity[2:] == original_identity[2:]
        ):
            raise PatchTransactionError(
                "Invalid workspace exchange identity."
            )

        expected_root = (
            original_identity[:2]
            + candidate_identity[2:]
        )

        expected_candidate = (
            candidate_identity[:2]
            + original_identity[2:]
        )

        def inspect_exchange_state():
            verified_root = _validate_workspace_path(root)
            verified_candidate = _validate_workspace_path(
                candidate
            )

            current = (
                _identity(verified_root),
                _identity(verified_candidate),
            )

            if current == (
                expected_root,
                expected_candidate,
            ):
                return "published"

            if current == (
                original_identity,
                candidate_identity,
            ):
                return "unchanged"

            return "uncertain"

        def verified_state():
            try:
                return inspect_exchange_state()
            except (OSError, PatchTransactionError):
                return "uncertain"

        try:
            exchange_workspaces(root, candidate)

        except Exception as exc:
            outcome = verified_state()

            if outcome == "published":
                active[key] = expected_root

                raise WorkspaceExchangePublishedError(
                    "Workspace exchanged, but operation failed."
                ) from exc

            if outcome == "unchanged":
                raise

            active[key] = None

            raise WorkspaceExchangeUncertainError(
                "Workspace exchange state is uncertain."
            ) from exc

        outcome = verified_state()

        if outcome == "published":
            active[key] = expected_root
            return

        if outcome == "unchanged":
            raise PatchTransactionError(
                "Workspace exchange identity verification failed."
            )

        active[key] = None

        raise WorkspaceExchangeUncertainError(
            "Workspace exchange state is uncertain."
        )
