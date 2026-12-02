from pathlib import Path

import pytest

from installer import python_environment as module

from installer.python_environment import (
    PythonEnvironmentError,
    PythonEnvironmentPlan,
    isolated_python_environment,
    plan_python_environment,
    resolve_base_python,
    validate_python_version,
)


@pytest.fixture
def program(tmp_path):
    root = tmp_path / "speedy_oscam_build"
    root.mkdir()

    (root / "requirements.txt").write_text(
        "fastapi==0.163.2\\n",
        encoding="utf-8",
    )

    return root


def test_complete_environment_plan(program):
    result = plan_python_environment(program)

    assert isinstance(
        result, PythonEnvironmentPlan
    )

    assert result.program_root == program
    assert result.environment_root == (
        program / ".venv"
    )

    assert result.interpreter == (
        program / ".venv" / "bin" / "python"
    )

    assert result.requirements == (
        program / "requirements.txt"
    )

    assert result.creation_required is True
    assert result.creation_authorized is False


def test_no_environment_created(program):
    before = sorted(program.iterdir())

    plan_python_environment(program)

    assert sorted(program.iterdir()) == before
    assert not (program / ".venv").exists()


def test_isolated_creation_command(program):
    import sys
    result = plan_python_environment(program)

    assert result.create_command == (
        str(result.base_python),
        "-I",
        "-m",
        "venv",
        "--without-pip",
        *(
            ("--without-scm-ignore-files",)
            if sys.version_info[:2] >= (3, 13)
            else ()
        ),
        str(program / ".venv"),
    )


def test_base_python_is_absolute():
    result = resolve_base_python()

    assert result.is_absolute()
    assert result.is_file()


def test_parent_environment_preserved(
    program, tmp_path
):
    parent_environment = tmp_path / ".venv"
    parent_environment.mkdir()

    marker = parent_environment / "marker"
    marker.write_bytes(b"patch manager environment")

    result = plan_python_environment(program)

    assert result.environment_root != (
        parent_environment
    )

    assert marker.read_bytes() == (
        b"patch manager environment"
    )


def test_paths_with_spaces(tmp_path):
    parent = tmp_path / "Patch Manager Test"
    parent.mkdir()

    root = parent / "speedy_oscam_build"
    root.mkdir()

    (root / "requirements.txt").write_bytes(
        b"fastapi==0.163.2"
    )

    result = plan_python_environment(root)

    assert result.create_command[-1] == (
        str(root / ".venv")
    )


@pytest.mark.parametrize(
    "version",
    [
        (3, 11),
        (3, 12),
        (3, 13),
        (3, 14, 4),
    ],
)
def test_supported_python_versions(version):
    assert validate_python_version(
        version
    ) == version


@pytest.mark.parametrize(
    "version",
    [
        (2, 7),
        (3, 10),
        (4, 0),
        (3,),
        (),
        (3, True),
        (3, -1),
        ("3", 14),
        "3.14",
        None,
    ],
)
def test_unsupported_python_versions(version):
    with pytest.raises(PythonEnvironmentError):
        validate_python_version(version)


@pytest.mark.parametrize(
    "path",
    [
        Path("/"),
        Path("relative/path"),
        Path("/tmp/../speedy_oscam_build"),
        "/tmp/speedy_oscam_build",
        None,
    ],
)
def test_invalid_installation_paths(path):
    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(path)


def test_wrong_installation_name(tmp_path):
    root = tmp_path / "oscam_patch_manager"
    root.mkdir()

    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(root)


def test_missing_program_directory(tmp_path):
    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(
            tmp_path / "speedy_oscam_build"
        )


def test_missing_requirements(program):
    (program / "requirements.txt").unlink()

    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(program)


def test_empty_requirements(program):
    (program / "requirements.txt").write_bytes(
        b""
    )

    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(program)


def test_symlink_requirements(program, tmp_path):
    target = tmp_path / "external.txt"
    target.write_bytes(b"external requirements")

    requirements = program / "requirements.txt"
    requirements.unlink()
    requirements.symlink_to(target)

    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(program)


def test_hardlinked_requirements(program, tmp_path):
    import os

    requirements = program / "requirements.txt"

    os.link(
        requirements,
        tmp_path / "external.txt",
    )

    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(program)


def test_existing_environment_rejected(program):
    environment = program / ".venv"
    environment.mkdir()

    marker = environment / "marker"
    marker.write_bytes(b"preserve")

    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(program)

    assert marker.read_bytes() == b"preserve"


def test_environment_symlink_rejected(
    program, tmp_path
):
    external = tmp_path / "external"
    external.mkdir()

    (program / ".venv").symlink_to(
        external,
        target_is_directory=True,
    )

    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(program)


def test_broken_environment_symlink(program):
    (program / ".venv").symlink_to(
        program / "missing"
    )

    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(program)


def test_program_symlink_rejected(
    program, tmp_path
):
    parent = tmp_path / "alias"
    parent.mkdir()

    link = parent / "speedy_oscam_build"
    link.symlink_to(
        program,
        target_is_directory=True,
    )

    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(link)


def test_parent_symlink_rejected(
    program, tmp_path
):
    alias = tmp_path / "parent-alias"

    alias.symlink_to(
        program.parent,
        target_is_directory=True,
    )

    with pytest.raises(PythonEnvironmentError):
        plan_python_environment(
            alias / program.name
        )


def test_environment_isolation(monkeypatch):
    variables = [
        "PYTHONPATH",
        "PYTHONHOME",
        "VIRTUAL_ENV",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "PIP_TRUSTED_HOST",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "LD_PRELOAD",
    ]

    for name in variables:
        monkeypatch.setenv(name, "external")

    result = isolated_python_environment()

    for name in variables:
        assert name not in result

    assert result["PYTHONNOUSERSITE"] == "1"
    assert result["PIP_CONFIG_FILE"] == "/dev/null"


def test_missing_base_python(monkeypatch):
    monkeypatch.setattr(
        module.sys,
        "_base_executable",
        None,
    )

    with pytest.raises(PythonEnvironmentError):
        resolve_base_python()


def test_invalid_base_python(monkeypatch):
    monkeypatch.setattr(
        module.sys,
        "_base_executable",
        "relative/python",
    )

    with pytest.raises(PythonEnvironmentError):
        resolve_base_python()


def test_nonexistent_base_python(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        module.sys,
        "_base_executable",
        str(tmp_path / "missing-python"),
    )

    with pytest.raises(PythonEnvironmentError):
        resolve_base_python()


def test_plan_does_not_execute_commands(
    program, monkeypatch
):
    import subprocess

    def forbidden(*args, **kwargs):
        pytest.fail("Command execution prohibited.")

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )

    result = plan_python_environment(program)

    assert result.creation_authorized is False
    assert not result.environment_root.exists()
