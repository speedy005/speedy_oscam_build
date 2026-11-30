"""Controlled process execution for prepared patches."""

import os
import subprocess
from pathlib import Path

from .application import PatchProcessResult

from .service import (
    PatchExecutionPlan,
    PatchManagerError,
    MAX_PATCH_BYTES,
)

from .transaction import (
    validate_staged_workspace,
)


MAX_OUTPUT_BYTES = 16 * 1024


def patch_process_environment() -> dict[str, str]:
    """Construct a minimal independent process environment."""

    return {
        "PATH": "/usr/bin:/bin",
        "HOME": "/nonexistent",
        "XDG_CONFIG_HOME": "/nonexistent",
        "LC_ALL": "C",
        "LANG": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_COUNT": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_CEILING_DIRECTORIES": "/",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM": "0",
    }


def build_patch_command(
    plan: PatchExecutionPlan,
    dry_run: bool,
) -> list[str]:
    """Construct commands without accepting arbitrary arguments."""

    if type(dry_run) is not bool:
        raise PatchManagerError(
            "Invalid dry-run flag."
        )

    if (
        type(plan.strip) is not int
        or plan.strip not in (0, 1)
    ):
        raise PatchManagerError(
            "Unsupported patch strip level."
        )

    if type(plan.binary) is not bool:
        raise PatchManagerError(
            "Invalid patch type."
        )

    if plan.binary:
        command = [
            "/usr/bin/git",
            "-c", "core.hooksPath=/dev/null",
            "-c", "core.attributesFile=/dev/null",
            "apply",
            "--whitespace=nowarn",
        ]

        if dry_run:
            command.append("--check")

        return command + [
            f"-p{plan.strip}",
            "-",
        ]

    command = [
        "/usr/bin/patch",
        "--batch",
        "--forward",
        "--no-backup-if-mismatch",
        "--reject-file=-",
    ]

    if dry_run:
        command.append("--dry-run")

    return command + [
        f"-p{plan.strip}",
    ]


def run_patch_process(
    plan: PatchExecutionPlan,
    dry_run: bool,
    timeout_seconds: float,
) -> PatchProcessResult:
    """Execute a prepared patch in a controlled workspace."""

    if not isinstance(plan, PatchExecutionPlan):
        raise PatchManagerError(
            "Invalid patch execution plan."
        )

    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(
            timeout_seconds, (int, float)
        )
        or not 0 < timeout_seconds <= 600
    ):
        raise PatchManagerError(
            "Invalid patch execution timeout."
        )

    if (
        not isinstance(plan.data, bytes)
        or not plan.data
        or len(plan.data) > MAX_PATCH_BYTES
    ):
        raise PatchManagerError(
            "Invalid patch execution data."
        )

    workspace = Path(plan.workspace)

    validate_staged_workspace(workspace)

    command = build_patch_command(
        plan, dry_run
    )

    environment = patch_process_environment()

    environment["GIT_CEILING_DIRECTORIES"] = str(
        workspace.absolute().parent
    )

    try:
        result = subprocess.run(
            command,
            cwd=workspace,
            input=plan.data,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
            shell=False,
            env=environment,
            close_fds=True,
            start_new_session=True,
        )

    except (
        OSError,
        subprocess.TimeoutExpired,
    ) as exc:
        raise PatchManagerError(
            f"Patch process failed: {exc}"
        ) from exc

    validate_staged_workspace(workspace)

    return PatchProcessResult(
        returncode=result.returncode,
        stdout=result.stdout[:MAX_OUTPUT_BYTES],
        stderr=result.stderr[:MAX_OUTPUT_BYTES],
    )
