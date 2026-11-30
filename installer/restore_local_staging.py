"""Filesystem-local staging for isolated restore tests."""

from dataclasses import dataclass
from pathlib import Path

import os
import stat
import tempfile

from installer.restore_filesystem_plan import (
    prepare_restore_filesystem_plan,
)


class RestoreLocalStagingError(RuntimeError):
    """Unsafe or unavailable local staging."""


@dataclass(frozen=True)
class RestoreLocalScope:
    scope: str
    target: Path
    workspace: Path
    incoming: Path
    rollback: Path
    identities: tuple


@dataclass(frozen=True)
class RestoreLocalStaging:
    program: RestoreLocalScope
    runtime: RestoreLocalScope
    control: Path
    production_authorized: bool = False


def _require(condition, message):
    if not condition:
        raise RestoreLocalStagingError(message)


def _identity(path):
    _require(
        path.resolve(strict=True) == path,
        "Noncanonical staging directory.",
    )

    info = path.lstat()

    _require(
        stat.S_ISDIR(info.st_mode),
        "Staging directory required.",
    )

    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
    )


def _isolated(sandbox):
    _require(
        isinstance(sandbox, Path)
        and sandbox.is_absolute()
        and sandbox.resolve(strict=True) == sandbox
        and sandbox.parent
        == Path(tempfile.gettempdir()).resolve()
        and sandbox.name.startswith((
            "speedy-restore-staging-",
            "speedy-restore-integration-",
        )),
        "Dedicated isolated staging fixture required.",
    )

    info = sandbox.lstat()

    _require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "Private staging fixture required.",
    )


def _sync_directory(path):
    descriptor = os.open(
        path,
        os.O_RDONLY
        | os.O_DIRECTORY
        | os.O_NOFOLLOW
        | os.O_CLOEXEC,
    )

    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _create_directory(path, created):
    path.mkdir(mode=0o700)

    identity = _identity(path)

    created.append((path, identity))

    _sync_directory(path)
    _sync_directory(path.parent)

    return identity


def _cleanup_created(created):
    for path, expected in reversed(created):
        _require(
            _identity(path) == expected,
            "Created directory identity changed.",
        )

        _require(
            not any(path.iterdir()),
            "Staging data retained.",
        )

        path.rmdir()
        _sync_directory(path.parent)


def _create_scope(scope, created):
    target_identity = _identity(scope.target)

    parent_identity = _identity(
        scope.staging_parent
    )

    workspace = Path(tempfile.mkdtemp(
        prefix=".speedy-restore-" + scope.scope + "-",
        dir=scope.staging_parent,
    ))

    workspace_identity = _identity(workspace)

    created.append((
        workspace,
        workspace_identity,
    ))

    _require(
        workspace_identity[0] == scope.device
        and target_identity[0] == scope.device,
        "Workspace filesystem mismatch.",
    )

    _sync_directory(workspace)
    _sync_directory(scope.staging_parent)

    incoming = workspace / "incoming"
    rollback = workspace / "rollback"

    incoming_identity = _create_directory(
        incoming, created
    )

    rollback_identity = _create_directory(
        rollback, created
    )

    _require(
        incoming_identity[0]
        == rollback_identity[0]
        == scope.device,
        "Exchange filesystem mismatch.",
    )

    _require(
        _identity(scope.target) == target_identity
        and _identity(scope.staging_parent)
        == parent_identity,
        "Staging parent or target changed.",
    )

    return RestoreLocalScope(
        scope=scope.scope,
        target=scope.target,
        workspace=workspace,
        incoming=incoming,
        rollback=rollback,
        identities=(
            target_identity,
            parent_identity,
            workspace_identity,
            incoming_identity,
            rollback_identity,
        ),
    )


def _verify_scope(scope):
    paths = (
        scope.target,
        scope.target.parent,
        scope.workspace,
        scope.incoming,
        scope.rollback,
    )

    _require(
        scope.workspace.parent
        == scope.target.parent
        and scope.workspace.name.startswith(
            ".speedy-restore-" + scope.scope + "-"
        )
        and scope.incoming
        == scope.workspace / "incoming"
        and scope.rollback
        == scope.workspace / "rollback",
        "Invalid staging structure.",
    )

    _require(
        tuple(
            _identity(path) for path in paths
        ) == scope.identities,
        "Staging directory identity changed.",
    )

    _require(
        len({
            identity[0]
            for identity in scope.identities
        }) == 1,
        "Staging filesystem changed.",
    )

    _require(
        set(scope.workspace.iterdir())
        == {scope.incoming, scope.rollback},
        "Unexpected workspace content.",
    )


def _verify(sandbox, staging):
    _isolated(sandbox)

    _require(
        isinstance(staging, RestoreLocalStaging)
        and staging.program.scope == "program"
        and staging.runtime.scope == "runtime"
        and staging.program.target
        == sandbox / "program"
        and staging.runtime.target
        == sandbox / "runtime"
        and staging.control == sandbox / "control",
        "Staging fixture mismatch.",
    )

    _verify_scope(staging.program)
    _verify_scope(staging.runtime)

    _require(
        staging.program.workspace
        != staging.runtime.workspace,
        "Staging workspaces overlap.",
    )


def create_isolated_restore_staging(sandbox):
    """Create separate workspaces in a test fixture."""

    created = []

    try:
        _isolated(sandbox)

        plan = prepare_restore_filesystem_plan(
            sandbox / "program",
            sandbox / "runtime",
            sandbox / "control",
        )

        program = _create_scope(
            plan.program, created
        )

        runtime = _create_scope(
            plan.runtime, created
        )

        staging = RestoreLocalStaging(
            program=program,
            runtime=runtime,
            control=plan.control,
        )

        _verify(sandbox, staging)

        return staging

    except Exception as exc:
        try:
            _cleanup_created(created)

        except Exception as cleanup_exc:
            raise RestoreLocalStagingError(
                "Staging preparation failed; "
                "remaining evidence retained."
            ) from cleanup_exc

        raise RestoreLocalStagingError(
            "Cannot create isolated staging."
        ) from exc


def verify_isolated_restore_staging(
    sandbox, staging
):
    """Revalidate all staging directory identities."""

    try:
        _verify(sandbox, staging)

        return staging

    except Exception as exc:
        raise RestoreLocalStagingError(
            "Cannot verify isolated staging."
        ) from exc


def remove_empty_isolated_restore_staging(
    sandbox, staging
):
    """Remove only verified and empty workspaces."""

    try:
        _verify(sandbox, staging)

        created = []

        for scope in (
            staging.program,
            staging.runtime,
        ):
            for path, identity in (
                (
                    scope.workspace,
                    scope.identities[2],
                ),
                (
                    scope.incoming,
                    scope.identities[3],
                ),
                (
                    scope.rollback,
                    scope.identities[4],
                ),
            ):
                created.append((path, identity))

            _require(
                not any(scope.incoming.iterdir())
                and not any(scope.rollback.iterdir()),
                "Nonempty staging retained.",
            )

        _cleanup_created(created)

    except Exception as exc:
        raise RestoreLocalStagingError(
            "Cannot remove isolated staging; "
            "remaining data retained."
        ) from exc
