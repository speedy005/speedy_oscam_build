import hashlib
import sys

import pytest

from installer.python_environment import (
    resolve_base_python,
)

from installer.python_dependencies import (
    Dependency,
    DependencyPlanningError,
    MAX_REQUIREMENTS,
    MAX_REQUIREMENTS_BYTES,
    PACKAGE_INDEX,
    normalize_package_name,
    parse_requirements,
    read_requirements,
    plan_dependencies,
)


@pytest.fixture
def program(tmp_path):
    root = tmp_path / "speedy_oscam_build"
    root.mkdir()

    requirements = root / "requirements.txt"

    requirements.write_bytes(
        b"fastapi==0.163.2\n"
        b"pydantic==2.14.3\n"
        b"uvicorn==0.54.0\n"
    )

    environment = root / ".venv"
    binaries = environment / "bin"
    binaries.mkdir(parents=True)

    base = resolve_base_python()

    version = ".".join(
        str(part)
        for part in sys.version_info[:3]
    )

    library = (
        environment
        / "lib"
        / ("python" + ".".join(
            str(part)
            for part in sys.version_info[:2]
        ))
        / "site-packages"
    )

    library.mkdir(parents=True)

    (environment / "pyvenv.cfg").write_text(
        f"home = {base.parent}\n"
        f"version = {version}\n"
        "include-system-site-packages = false\n"
        f"executable = {base}\n",
        encoding="utf-8",
    )

    (binaries / "python").symlink_to(base)

    return root


def test_project_dependencies(program):
    result = parse_requirements(
        (program / "requirements.txt").read_bytes()
    )

    assert result == (
        Dependency("fastapi", "0.163.2"),
        Dependency("pydantic", "2.14.3"),
        Dependency("uvicorn", "0.54.0"),
    )


def test_comments_and_empty_lines():
    assert parse_requirements(
        b"# Comment\n\nfastapi==1.2.3\n"
    ) == (
        Dependency("fastapi", "1.2.3"),
    )


def test_windows_line_endings():
    assert parse_requirements(
        b"fastapi==1.2.3\r\n"
        b"uvicorn==2.3.4\r\n"
    ) == (
        Dependency("fastapi", "1.2.3"),
        Dependency("uvicorn", "2.3.4"),
    )


def test_normalized_package_names():
    assert normalize_package_name(
        "Example_Package.Name"
    ) == "example-package-name"


def test_sorted_dependencies():
    result = parse_requirements(
        b"zeta==1.0\nalpha==2.0\n"
    )

    assert tuple(
        item.name for item in result
    ) == ("alpha", "zeta")


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        b"",
        b"# Comment only",
        b"x" * (MAX_REQUIREMENTS_BYTES + 1),
        bytes([255]),
        b"fastapi==1.2.3\x00",
        b"fastapi==1.2.3\x7f",
        b"fastapi",
        b"fastapi>=1.2.3",
        b"fastapi~=1.2.3",
        b"fastapi==1.*",
        b"fastapi==1.2.3rc1",
        b"fastapi==1.2.3+local",
        b"fastapi==01.2.3",
        b"fastapi[all]==1.2.3",
        b"fastapi==1.2.3; python_version>'3.11'",
        b"fastapi @ https://example.com/package.whl",
        b"https://example.com/package.whl",
        b"git+https://example.com/repository",
        b"./local-package",
        b"/tmp/local-package",
        b"-e ./package",
        b"-r external.txt",
        b"-c constraints.txt",
        b"--index-url https://example.com",
        b"--extra-index-url https://example.com",
        b"--trusted-host example.com",
        b"--find-links /tmp/packages",
        b"--no-binary=:all:",
        b"fastapi==1.2.3 --hash=sha256:1234",
        b"fastapi==1.2.3\nfastapi==1.2.3",
        b"FastAPI==1.2.3\nfastapi==2.0.0",
        b"some_package==1.0\nsome-package==2.0",
        b"pip==25.0",
        b"setuptools==80.0",
        b"wheel==1.0",
        b"a" * 257 + b"==1.0",
    ],
)
def test_rejected_requirements(raw):
    with pytest.raises(DependencyPlanningError):
        parse_requirements(raw)


def test_dependency_count_limit():
    raw = "\n".join(
        f"package-{index}==1.0"
        for index in range(
            MAX_REQUIREMENTS + 1
        )
    ).encode("ascii")

    with pytest.raises(DependencyPlanningError):
        parse_requirements(raw)


def test_complete_dependency_plan(program):
    result = plan_dependencies(program)

    assert result.program_root == program

    assert result.interpreter == (
        program / ".venv" / "bin" / "python"
    )

    assert len(result.requirements) == 3

    assert result.installation_authorized is False
    assert result.network_authorized is False
    assert result.dependency_hashes_verified is False


def test_requirements_digest(program):
    result = plan_dependencies(program)

    expected = hashlib.sha256(
        (program / "requirements.txt").read_bytes()
    ).hexdigest()

    assert result.requirements_sha256 == expected


def test_bootstrap_command(program):
    result = plan_dependencies(program)

    assert result.bootstrap_command == (
        str(result.interpreter),
        "-I",
        "-m",
        "ensurepip",
        "--default-pip",
    )


def test_installation_command(program):
    plan = plan_dependencies(program)
    assert plan.installation_command == ()
    assert plan.installation_authorized is False
    assert plan.network_authorized is False


def test_verification_command(program):
    result = plan_dependencies(program)

    assert result.verification_command == (
        str(result.interpreter),
        "-I",
        "-m",
        "pip",
        "--isolated",
        "check",
    )


def test_environment_isolation(
    program, monkeypatch
):
    for name in (
        "PYTHONPATH",
        "PYTHONHOME",
        "VIRTUAL_ENV",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "PIP_TRUSTED_HOST",
        "HTTPS_PROXY",
    ):
        monkeypatch.setenv(name, "external")

    result = plan_dependencies(program)

    environment = dict(
        result.execution_environment
    )

    assert "PYTHONPATH" not in environment
    assert "VIRTUAL_ENV" not in environment
    assert "PIP_EXTRA_INDEX_URL" not in environment
    assert "HTTPS_PROXY" not in environment

    assert environment["PIP_CONFIG_FILE"] == "/dev/null"
    assert environment["PIP_NO_CACHE_DIR"] == "1"


def test_no_commands_executed(
    program, monkeypatch
):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )

    monkeypatch.setattr(
        socket, "create_connection", forbidden
    )

    result = plan_dependencies(program)

    assert result.installation_authorized is False


def test_no_files_modified(program):
    before = {
        str(path): path.lstat().st_mtime_ns
        for path in program.rglob("*")
    }

    plan_dependencies(program)

    after = {
        str(path): path.lstat().st_mtime_ns
        for path in program.rglob("*")
    }

    assert before == after


def test_missing_environment_rejected(program):
    (
        program / ".venv" / "bin" / "python"
    ).unlink()

    with pytest.raises(DependencyPlanningError):
        plan_dependencies(program)


def test_missing_requirements(program):
    (program / "requirements.txt").unlink()

    with pytest.raises(DependencyPlanningError):
        plan_dependencies(program)


def test_requirements_symlink(
    program, tmp_path
):
    path = program / "requirements.txt"

    external = tmp_path / "external.txt"
    external.write_bytes(path.read_bytes())

    path.unlink()
    path.symlink_to(external)

    with pytest.raises(DependencyPlanningError):
        read_requirements(path)


def test_requirements_hardlink(
    program, tmp_path
):
    import os

    path = program / "requirements.txt"

    os.link(
        path,
        tmp_path / "external.txt",
    )

    with pytest.raises(DependencyPlanningError):
        read_requirements(path)


def test_oversized_requirements(program):
    path = program / "requirements.txt"

    path.write_bytes(
        b"x" * (MAX_REQUIREMENTS_BYTES + 1)
    )

    with pytest.raises(DependencyPlanningError):
        read_requirements(path)


def test_patch_manager_environment_preserved(
    program, tmp_path
):
    parent = tmp_path / ".venv"
    parent.mkdir()

    marker = parent / "marker"
    marker.write_bytes(b"preserve")

    result = plan_dependencies(program)

    assert result.interpreter != (
        parent / "bin" / "python"
    )

    assert marker.read_bytes() == b"preserve"
