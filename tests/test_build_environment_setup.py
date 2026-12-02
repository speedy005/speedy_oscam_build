"""Independent Python environment planning tests."""

from pathlib import Path
import sys

import pytest

from app.core.installation_layout import InstallationLayout

from installer.environment_setup import (
    plan_environment_setup,
    clean_python_environment,
)


@pytest.fixture
def layout(tmp_path):
    program = tmp_path / "Patch Manager" / "speedy_oscam_build"
    runtime = tmp_path / "runtime"

    program.mkdir(parents=True)
    runtime.mkdir()

    (program / "requirements.txt").write_text(
        "pytest\n"
    )

    (runtime / "settings").write_text(
        "existing settings"
    )

    return InstallationLayout(
        program_root=program,
        runtime_root=runtime,
    )


def test_environment_plan(layout):
    plan = plan_environment_setup(layout)

    assert plan.environment_root == (
        layout.program_root / ".venv"
    )

    assert plan.python == (
        layout.program_root / ".venv/bin/python"
    )

    assert len(plan.steps) == 2
    assert not plan.execution_performed
    assert not plan.installation_complete
    assert not plan.environment_root.exists()


def test_environment_command(layout):
    plan = plan_environment_setup(layout)

    assert plan.steps[0].command == (
        str(Path(sys.executable).resolve()),
        "-I",
        "-m",
        "venv",
        "--without-pip",
        *(
            ("--without-scm-ignore-files",)
            if sys.version_info[:2] >= (3, 13)
            else ()
        ),
        str(layout.virtual_environment),
    )


def test_no_unguarded_dependency_command(layout):
    plan = plan_environment_setup(layout)

    assert all(
        "pip" not in step.command
        for step in plan.steps
    )


def test_preparation_phases_only(layout):
    plan = plan_environment_setup(layout)

    assert tuple(step.phase for step in plan.steps) == (
        "environment_creation",
        "python_verification",
    )


def test_python_verification(layout):
    plan = plan_environment_setup(layout)

    assert plan.steps[1].command[0] == str(
        layout.python
    )

    assert "sys.prefix != sys.base_prefix" in (
        plan.steps[1].command[-1]
    )


def test_existing_environment_preserved(layout):
    layout.virtual_environment.mkdir()

    marker = (
        layout.virtual_environment / "existing"
    )

    marker.write_text("unchanged")

    with pytest.raises(ValueError):
        plan_environment_setup(layout)

    assert marker.read_text() == "unchanged"


def test_environment_symlink_refused(layout):
    layout.virtual_environment.symlink_to(
        layout.runtime_root
    )

    with pytest.raises(ValueError):
        plan_environment_setup(layout)

    assert layout.virtual_environment.is_symlink()


def test_missing_requirements(layout):
    (layout.program_root / "requirements.txt").unlink()

    with pytest.raises(ValueError):
        plan_environment_setup(layout)


def test_requirements_symlink_refused(layout):
    requirements = (
        layout.program_root / "requirements.txt"
    )

    requirements.unlink()

    requirements.symlink_to(
        layout.runtime_root / "settings"
    )

    with pytest.raises(ValueError):
        plan_environment_setup(layout)


@pytest.mark.parametrize(
    "bootstrap",
    [
        Path("relative-python"),
        Path("/nonexistent-python"),
        True,
    ],
)
def test_invalid_bootstrap(layout, bootstrap):
    with pytest.raises(ValueError):
        plan_environment_setup(
            layout,
            bootstrap_python=bootstrap,
        )


def test_clean_python_environment():
    original = {
        "PATH": "/usr/bin",
        "HOME": "/home/example",
        "PYTHONPATH": "/other/application",
        "PYTHONHOME": "/other/python",
        "VIRTUAL_ENV": "/other/venv",
        "PIP_INDEX_URL": "https://example.invalid",
        "PIP_TARGET": "/other/target",
    }

    cleaned = clean_python_environment(original)

    for name in (
        "PYTHONPATH",
        "PYTHONHOME",
        "VIRTUAL_ENV",
        "PIP_INDEX_URL",
        "PIP_TARGET",
    ):
        assert name not in cleaned
        assert name in original

    assert cleaned["PATH"] == "/usr/bin"
    assert cleaned["HOME"] == "/home/example"
    assert cleaned["PYTHONNOUSERSITE"] == "1"
    assert cleaned["PIP_CONFIG_FILE"] == "/dev/null"
    assert cleaned["PIP_NO_INDEX"] == "1"
    assert cleaned["PIP_NO_CACHE_DIR"] == "1"


def test_runtime_data_preserved(layout):
    first = plan_environment_setup(layout)
    second = plan_environment_setup(layout)

    assert first == second

    assert (
        layout.runtime_root / "settings"
    ).read_text() == "existing settings"

    assert not layout.virtual_environment.exists()
