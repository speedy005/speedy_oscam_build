import sys
from pathlib import Path

import pytest

from installer.python_environment import (
    PythonEnvironmentError,
    resolve_base_python,
)

from installer.python_environment_verification import (
    MAX_CONFIG_BYTES,
    parse_environment_config,
    parse_config_version,
    verify_python_environment,
)


@pytest.fixture
def environment(tmp_path):
    root = tmp_path / "speedy_oscam_build"
    root.mkdir()

    (root / "requirements.txt").write_bytes(
        b"fastapi==0.163.2"
    )

    venv = root / ".venv"
    binaries = venv / "bin"
    binaries.mkdir(parents=True)

    base = resolve_base_python()

    version = ".".join(
        str(part) for part in sys.version_info[:3]
    )

    library = (
        venv
        / "lib"
        / ("python" + ".".join(
            str(part) for part in sys.version_info[:2]
        ))
        / "site-packages"
    )

    library.mkdir(parents=True)

    configuration = (
        f"home = {base.parent}\n"
        f"version = {version}\n"
        "include-system-site-packages = false\n"
        f"executable = {base}\n"
    )

    (venv / "pyvenv.cfg").write_text(
        configuration,
        encoding="utf-8",
    )

    (binaries / "python").symlink_to(base)

    return root


def test_valid_environment(environment):
    result = verify_python_environment(environment)

    assert result.structure_verified is True
    assert result.execution_verified is False
    assert result.dependencies_verified is False
    assert result.startup_authorized is False

    assert result.environment_root == (
        environment / ".venv"
    )

    assert result.base_python == resolve_base_python()


def test_verification_does_not_execute(
    environment, monkeypatch
):
    import subprocess

    def forbidden(*args, **kwargs):
        pytest.fail("Execution prohibited.")

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )

    verify_python_environment(environment)


def test_verification_does_not_modify(environment):
    before = {
        str(path): path.lstat().st_mtime_ns
        for path in environment.rglob("*")
    }

    verify_python_environment(environment)

    after = {
        str(path): path.lstat().st_mtime_ns
        for path in environment.rglob("*")
    }

    assert before == after


def test_missing_environment(tmp_path):
    root = tmp_path / "speedy_oscam_build"
    root.mkdir()

    (root / "requirements.txt").write_bytes(
        b"requirements"
    )

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(root)


def test_missing_configuration(environment):
    (environment / ".venv" / "pyvenv.cfg").unlink()

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_missing_interpreter(environment):
    (environment / ".venv" / "bin" / "python").unlink()

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_broken_interpreter(environment):
    interpreter = (
        environment / ".venv" / "bin" / "python"
    )

    interpreter.unlink()

    interpreter.symlink_to(
        environment / "missing"
    )

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_foreign_interpreter(environment, tmp_path):
    interpreter = (
        environment / ".venv" / "bin" / "python"
    )

    foreign = tmp_path / "foreign-python"
    foreign.write_bytes(b"foreign")
    foreign.chmod(0o700)

    interpreter.unlink()
    interpreter.symlink_to(foreign)

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_regular_interpreter_rejected(environment):
    interpreter = (
        environment / ".venv" / "bin" / "python"
    )

    interpreter.unlink()
    interpreter.write_bytes(b"unverified executable")
    interpreter.chmod(0o700)

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_configuration_symlink(
    environment, tmp_path
):
    config = environment / ".venv" / "pyvenv.cfg"

    external = tmp_path / "external.cfg"
    external.write_bytes(config.read_bytes())

    config.unlink()
    config.symlink_to(external)

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_configuration_hardlink(
    environment, tmp_path
):
    import os

    config = environment / ".venv" / "pyvenv.cfg"

    os.link(config, tmp_path / "external.cfg")

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_system_packages_rejected(environment):
    config = environment / ".venv" / "pyvenv.cfg"

    config.write_text(
        config.read_text().replace(
            " = false", " = true"
        ),
        encoding="utf-8",
    )

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_wrong_python_version(environment):
    config = environment / ".venv" / "pyvenv.cfg"

    version = ".".join(
        str(part) for part in sys.version_info[:3]
    )

    config.write_text(
        config.read_text().replace(
            f"version = {version}",
            "version = 3.99.0",
        ),
        encoding="utf-8",
    )

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_wrong_base_directory(environment):
    config = environment / ".venv" / "pyvenv.cfg"

    config.write_text(
        config.read_text().replace(
            f"home = {resolve_base_python().parent}",
            f"home = {environment}",
        ),
        encoding="utf-8",
    )

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_wrong_configured_executable(environment):
    config = environment / ".venv" / "pyvenv.cfg"

    config.write_text(
        config.read_text().replace(
            f"executable = {resolve_base_python()}",
            f"executable = {environment}",
        ),
        encoding="utf-8",
    )

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_missing_site_packages(environment):
    library = (
        environment
        / ".venv"
        / "lib"
        / ("python" + ".".join(
            str(part) for part in sys.version_info[:2]
        ))
        / "site-packages"
    )

    library.rmdir()

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


def test_redirected_site_packages(
    environment, tmp_path
):
    library = (
        environment
        / ".venv"
        / "lib"
        / ("python" + ".".join(
            str(part) for part in sys.version_info[:2]
        ))
        / "site-packages"
    )

    external = tmp_path / "foreign-packages"
    external.mkdir()

    library.rmdir()
    library.symlink_to(external)

    with pytest.raises(PythonEnvironmentError):
        verify_python_environment(environment)


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        b"",
        b"x" * (MAX_CONFIG_BYTES + 1),
        bytes([0]),
        bytes([255]),
        b"invalid",
        b"home = /usr/bin",
        b"home = ",
        b"= value",
        b"home = /usr/bin\nhome = /tmp",
        b"home = /usr/bin\nHOME = /tmp",
    ],
)
def test_invalid_configuration(raw):
    with pytest.raises(PythonEnvironmentError):
        parse_environment_config(raw)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "3",
        "3.14",
        "3.14.0rc1",
        "2.7.0",
        "3.10.0",
        "4.0.0",
        "invalid",
        "3.14.0.1",
    ],
)
def test_invalid_config_version(value):
    with pytest.raises(PythonEnvironmentError):
        parse_config_version(value)


@pytest.mark.parametrize(
    "value",
    ["3.11.0", "3.12.1", "3.13.2", "3.14.4"],
)
def test_valid_config_version(value):
    assert parse_config_version(value) == tuple(
        int(part) for part in value.split(".")
    )


def test_valid_configuration():
    result = parse_environment_config(
        b"home = /usr/bin\n"
        b"version = 3.14.4\n"
        b"include-system-site-packages = false\n"
    )

    assert result["home"] == "/usr/bin"

    assert result["version"] == "3.14.4"


def test_patch_manager_environment_preserved(
    environment, tmp_path
):
    parent = tmp_path / ".venv"
    parent.mkdir()

    marker = parent / "marker"
    marker.write_bytes(b"preserve")

    verify_python_environment(environment)

    assert marker.read_bytes() == b"preserve"
