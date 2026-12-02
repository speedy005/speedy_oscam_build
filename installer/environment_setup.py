"""Independent Python environment command planning."""

from dataclasses import dataclass
from pathlib import Path
import os
import sys

from app.core.installation_layout import InstallationLayout
from installer.python_environment import (
    _speedy_venv_scm_options,
    resolve_base_python,
)


@dataclass(frozen=True)
class EnvironmentStep:
    phase: str
    command: tuple[str, ...]


@dataclass(frozen=True)
class EnvironmentSetupPlan:
    program_root: Path
    environment_root: Path
    python: Path
    requirements: Path
    steps: tuple[EnvironmentStep, ...]
    execution_performed: bool = False
    installation_complete: bool = False


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def clean_python_environment(environment=None):
    """Avoid inheriting another application's Python environment."""

    result = dict(
        os.environ if environment is None else environment
    )

    for name in tuple(result):
        if (
            name.startswith("PYTHON")
            or name.startswith("PIP_")
            or name in {
                "VIRTUAL_ENV",
                "VIRTUAL_ENV_PROMPT",
                "__PYVENV_LAUNCHER__",
            }
        ):
            result.pop(name, None)

    result["PYTHONNOUSERSITE"] = "1"
    result["PIP_CONFIG_FILE"] = os.devnull
    result["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    result["PIP_NO_INPUT"] = "1"
    result["PIP_NO_INDEX"] = "1"
    result["PIP_NO_CACHE_DIR"] = "1"

    return result


def plan_environment_setup(
    layout,
    *,
    bootstrap_python=None,
):
    """Prepare commands without executing or downloading anything."""

    _require(
        isinstance(layout, InstallationLayout),
        "Installation layout required.",
    )

    root = layout.program_root

    _require(
        root.is_dir()
        and root.resolve(strict=True) == root,
        "Invalid program directory.",
    )

    environment = layout.virtual_environment
    interpreter = layout.python
    requirements = root / "requirements.txt"

    _require(
        not os.path.lexists(environment),
        "Existing environment must not be overwritten.",
    )

    _require(
        requirements.is_file()
        and not requirements.is_symlink()
        and requirements.resolve(strict=True)
            == requirements,
        "Invalid requirements file.",
    )

    bootstrap = (
        resolve_base_python()
        if bootstrap_python is None
        else bootstrap_python
    )

    _require(
        isinstance(bootstrap, Path)
        and bootstrap.is_absolute()
        and bootstrap.is_file()
        and os.access(bootstrap, os.X_OK),
        "Invalid bootstrap Python interpreter.",
    )

    steps = (
        EnvironmentStep(
            phase="environment_creation",
            command=(
                str(bootstrap),
                "-I",
                "-m",
                "venv",
                "--without-pip",
                *_speedy_venv_scm_options(bootstrap),
                str(environment),
            ),
        ),
        EnvironmentStep(
            phase="python_verification",
            command=(
                str(interpreter),
                "-I",
                "-c",
                "import sys; "
                "assert sys.prefix != sys.base_prefix; "
                "print(sys.version)",
            ),
        ),
    )

    return EnvironmentSetupPlan(
        program_root=root,
        environment_root=environment,
        python=interpreter,
        requirements=requirements,
        steps=steps,
    )
