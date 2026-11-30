"""Isolated execution controller for environment setup."""

from dataclasses import dataclass
from pathlib import Path
import tempfile

from app.core.installation_layout import InstallationLayout

from installer.environment_setup import (
    plan_environment_setup,
    clean_python_environment,
)


class EnvironmentExecutionError(RuntimeError):
    """An environment setup phase failed."""


@dataclass(frozen=True)
class EnvironmentExecutionResult:
    program_root: Path
    completed_phases: tuple[str, ...]
    environment_verified: bool
    dependencies_verified: bool = False
    offline_installation_required: bool = True
    simulated: bool = True
    installation_complete: bool = False
    production_authorized: bool = False


def execute_isolated_environment(
    sandbox,
    *,
    runner,
    confirmed=False,
    progress=None,
):
    """Simulate Python environment preparation without packages."""

    if confirmed is not True:
        raise ValueError(
            "Explicit execution confirmation required."
        )

    if (
        not isinstance(sandbox, Path)
        or not sandbox.is_absolute()
        or sandbox.resolve(strict=True) != sandbox
        or sandbox.parent
            != Path(tempfile.gettempdir()).resolve()
        or not sandbox.name.startswith(
            "speedy-install-integration-"
        )
        or not sandbox.is_dir()
        or sandbox.stat().st_mode & 0o777 != 0o700
    ):
        raise ValueError(
            "Private isolated installation sandbox required."
        )

    if not callable(runner):
        raise ValueError("Execution runner required.")

    if progress is not None and not callable(progress):
        raise ValueError("Invalid progress callback.")

    program = sandbox / "speedy_oscam_build"
    runtime = sandbox / "runtime"

    if (
        program.is_symlink()
        or runtime.is_symlink()
        or not program.is_dir()
        or not runtime.is_dir()
    ):
        raise ValueError("Invalid isolated layout.")

    layout = InstallationLayout(
        program_root=program,
        runtime_root=runtime,
    )

    plan = plan_environment_setup(layout)

    environment = clean_python_environment()

    completed = []

    for index, step in enumerate(plan.steps, 1):
        if progress is not None:
            progress(
                step.phase, index - 1, len(plan.steps)
            )

        try:
            result = runner(
                step.command,
                cwd=plan.program_root,
                env=dict(environment),
            )

        except Exception as exc:
            raise EnvironmentExecutionError(
                f"Execution failed: {step.phase}"
            ) from exc

        if (
            type(result.returncode) is not int
            or result.returncode != 0
        ):
            raise EnvironmentExecutionError(
                f"Phase failed: {step.phase}; "
                f"exit code: {result.returncode}"
            )

        if step.phase == "environment_creation":
            if (
                layout.virtual_environment.is_symlink()
                or not layout.virtual_environment.is_dir()
                or not layout.python.is_file()
                or not (
                    layout.virtual_environment
                    / "pyvenv.cfg"
                ).is_file()
            ):
                raise EnvironmentExecutionError(
                    "Created environment is incomplete."
                )

        completed.append(step.phase)

        if progress is not None:
            progress(
                step.phase, index, len(plan.steps)
            )

    return EnvironmentExecutionResult(
        program_root=program,
        completed_phases=tuple(completed),
        environment_verified=True,
    )
