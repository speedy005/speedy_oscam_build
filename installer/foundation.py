"""Passive installation inspection and protected ownership."""

from contextlib import contextmanager
from pathlib import Path
import os
import stat

from app.core.installation_layout import InstallationLayout
from app.core.instance_lock import runtime_instance_lock
from app.core.version import read_version


REQUIRED_PROGRAM_FILES = (
    "VERSION",
    "CHANGELOG.md",
    "start.sh",
    "requirements.txt",
    "app/__init__.py",
    "app/__main__.py",
    "app/launcher.py",
    "app/main.py",
    "app/core/version.py",
)

REQUIRED_ENVIRONMENT_FILES = (
    ".venv/pyvenv.cfg",
    ".venv/bin/python",
)


def inspect_installation(layout: InstallationLayout) -> dict:
    """Inspect an installation without executing its programs."""

    if not isinstance(layout, InstallationLayout):
        raise ValueError("Invalid installation layout.")

    root = layout.program_root

    result = {
        "status": "not_installed",
        "version": None,
        "missing": [],
        "invalid": [],
        "verified": False,
        "installation_performed": False,
    }

    if root.is_symlink():
        result["status"] = "unsafe"
        result["invalid"].append(".")
        return result

    if not root.exists():
        return result

    if not root.is_dir():
        result["status"] = "unsafe"
        result["invalid"].append(".")
        return result

    for relative in (
        REQUIRED_PROGRAM_FILES
        + REQUIRED_ENVIRONMENT_FILES
    ):
        path = root / relative

        parents = path.relative_to(root).parts[:-1]
        current = root
        unsafe = False

        for component in parents:
            current = current / component

            if current.is_symlink():
                unsafe = True
                break

        if unsafe:
            result["invalid"].append(relative)
            continue

        # A normal venv interpreter may link to system Python.
        if path.is_symlink() and relative != ".venv/bin/python":
            result["invalid"].append(relative)
        elif not path.exists():
            result["missing"].append(relative)
        elif not path.is_file():
            result["invalid"].append(relative)

    if (
        ".venv/bin/python" not in result["missing"]
        and ".venv/bin/python" not in result["invalid"]
        and not os.access(layout.python, os.X_OK)
    ):
        result["invalid"].append(".venv/bin/python")

    if (
        "VERSION" not in result["missing"]
        and "VERSION" not in result["invalid"]
    ):
        try:
            result["version"] = read_version(
                layout.version_file
            )
        except (OSError, ValueError):
            result["invalid"].append("VERSION")

    if result["invalid"]:
        result["status"] = "unsafe"
    elif result["missing"]:
        result["status"] = "incomplete"
    else:
        result["status"] = "verification_required"

    return result


def installer_control_root(home: Path | None = None) -> Path:
    """Store installer locks outside Windows program storage."""

    home = Path.home() if home is None else home

    if (
        not isinstance(home, Path)
        or not home.is_absolute()
        or home == Path("/")
        or ".." in home.parts
    ):
        raise ValueError("Invalid installer home directory.")

    return (
        home / ".local" / "state"
        / "speedy-oscam-build" / "installer"
    )


@contextmanager
def installation_lock(control_root: Path):
    """Serialize installation and future update operations."""

    if not isinstance(control_root, Path):
        raise ValueError("Invalid installer control directory.")

    if not control_root.is_absolute():
        raise ValueError("Absolute control directory required.")

    with runtime_instance_lock(control_root) as root:
        info = root.lstat()

        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise ValueError("Unsafe installer control directory.")

        yield root
