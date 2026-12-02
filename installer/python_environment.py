"""Independent Python environment planning."""

from dataclasses import dataclass
from pathlib import Path
import os
import stat
import sys


MINIMUM_PYTHON = (3, 11)


class PythonEnvironmentError(ValueError):
    """Unsafe or unsupported Python environment."""


@dataclass(frozen=True)
class PythonEnvironmentPlan:
    program_root: Path
    environment_root: Path
    interpreter: Path
    requirements: Path
    base_python: Path
    create_command: tuple[str, ...]
    execution_environment: tuple[tuple[str, str], ...]
    creation_required: bool
    creation_authorized: bool = False


def _validate_absolute_path(path):
    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or path == Path("/")
        or ".." in path.parts
    ):
        raise PythonEnvironmentError(
            "Invalid absolute path."
        )

    return path


def _reject_symlink_components(path):
    for component in reversed(
        (path, *path.parents)
    ):
        if component.is_symlink():
            raise PythonEnvironmentError(
                "Symbolic path component rejected."
            )


def _require_directory(path):
    try:
        info = path.lstat()

    except OSError as exc:
        raise PythonEnvironmentError(
            "Required directory unavailable."
        ) from exc

    if not stat.S_ISDIR(info.st_mode):
        raise PythonEnvironmentError(
            "Required directory is unsafe."
        )


def _require_regular_file(path):
    try:
        info = path.lstat()

    except OSError as exc:
        raise PythonEnvironmentError(
            "Required file unavailable."
        ) from exc

    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_size <= 0
    ):
        raise PythonEnvironmentError(
            "Required file is unsafe."
        )


def validate_python_version(version):
    if (
        not isinstance(version, tuple)
        or len(version) < 2
        or any(
            type(value) is not int or value < 0
            for value in version
        )
    ):
        raise PythonEnvironmentError(
            "Invalid Python version."
        )

    if (
        version[0] != 3
        or version[:2] < MINIMUM_PYTHON
    ):
        raise PythonEnvironmentError(
            "Unsupported Python version."
        )

    return version


def resolve_base_python():
    validate_python_version(
        tuple(sys.version_info[:3])
    )

    executable = getattr(
        sys,
        "_base_executable",
        None,
    )

    if not executable:
        raise PythonEnvironmentError(
            "Base Python executable unavailable."
        )

    path = _validate_absolute_path(
        Path(executable)
    )

    try:
        resolved = path.resolve(strict=True)

    except (OSError, RuntimeError) as exc:
        raise PythonEnvironmentError(
            "Base Python resolution failed."
        ) from exc

    if (
        not resolved.is_file()
        or not os.access(resolved, os.X_OK)
    ):
        raise PythonEnvironmentError(
            "Base Python is not executable."
        )

    return resolved


def isolated_python_environment():
    """Minimal environment without inherited Python settings."""

    return {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "PIP_CONFIG_FILE": "/dev/null",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
    }


def plan_python_environment(program_root):
    """Plan creation without executing commands or writing files."""

    root = _validate_absolute_path(
        program_root
    )

    _reject_symlink_components(root)
    _require_directory(root)

    if root.name != "speedy_oscam_build":
        raise PythonEnvironmentError(
            "Unexpected standalone installation name."
        )

    requirements = root / "requirements.txt"

    _require_regular_file(requirements)

    environment = root / ".venv"

    _reject_symlink_components(environment)

    if environment.exists():
        raise PythonEnvironmentError(
            "Existing environment requires verification."
        )

    base = resolve_base_python()

    return PythonEnvironmentPlan(
        program_root=root,
        environment_root=environment,
        interpreter=environment / "bin" / "python",
        requirements=requirements,
        base_python=base,
        create_command=(
            str(base),
            "-I",
            "-m",
            "venv",
            "--without-pip",
            *_speedy_venv_scm_options(base),
            str(environment),
        ),
        execution_environment=tuple(
            sorted(
                isolated_python_environment().items()
            )
        ),
        creation_required=True,
    )


def _speedy_venv_scm_options(interpreter):
    """Select SCM options without executing another interpreter."""
    import sys
    from pathlib import Path

    executable = Path(interpreter).resolve(strict=True)
    native = resolve_base_python()

    if executable != native:
        raise ValueError(
            "Cannot determine alternate bootstrap Python version."
        )

    return (
        ("--without-scm-ignore-files",)
        if sys.version_info[:2] >= (3, 13)
        else ()
    )
