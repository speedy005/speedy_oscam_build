from pathlib import Path
from dataclasses import replace
import hashlib
import os
import sys

import pytest

from installer import bootstrap_security as module

from installer.bootstrap_security import (
    BootstrapSecurityError,
    measure_base_interpreter,
    verify_bootstrap_environment,
)

from installer.python_environment import (
    resolve_base_python,
)


def verify(installation):
    return verify_bootstrap_environment(
        installation[0]
    )


def environment_root(installation):
    return installation[0] / ".venv"


def site_packages(installation):
    version = ".".join(
        str(value)
        for value in sys.version_info[:2]
    )

    return (
        environment_root(installation)
        / "lib"
        / ("python" + version)
        / "site-packages"
    )


def test_valid_bootstrap(installation):
    result = verify(installation)

    assert result.empty_environment_verified is True
    assert result.interpreter_integrity_measured is True

    assert result.interpreter_authenticity_verified is False
    assert result.bootstrap_payload_verified is False
    assert result.bootstrap_authorized is False
    assert result.installation_authorized is False
    assert result.network_authorized is False
    assert result.execution_performed is False


def test_interpreter_digest(installation):
    result = verify(installation)

    assert result.interpreter_sha256 == (
        hashlib.sha256(
            result.base_python.read_bytes()
        ).hexdigest()
    )


def test_bootstrap_command(installation):
    result = verify(installation)

    assert result.bootstrap_command == (
        str(result.interpreter),
        "-I",
        "-m",
        "ensurepip",
        "--default-pip",
    )


def test_bootstrap_environment(installation, monkeypatch):
    monkeypatch.setenv(
        "PYTHONPATH",
        "/tmp/untrusted",
    )

    monkeypatch.setenv(
        "PIP_INDEX_URL",
        "https://example.com/simple",
    )

    result = verify(installation)

    environment = dict(
        result.execution_environment
    )

    assert "PYTHONPATH" not in environment
    assert "PYTHONHOME" not in environment
    assert "PIP_INDEX_URL" not in environment
    assert environment["PIP_NO_INDEX"] == "1"
    assert environment["PIP_CONFIG_FILE"] == "/dev/null"


@pytest.mark.parametrize(
    "filename",
    [
        "unexpected.pth",
        "sitecustomize.py",
        "usercustomize.py",
        "unexpected.py",
        "unexpected.so",
        "pip.py",
        "ensurepip.py",
        "__init__.py",
    ],
)
def test_existing_startup_content(
    installation, filename
):
    path = site_packages(installation) / filename

    path.write_bytes(
        b"raise RuntimeError('must not execute')\n"
    )

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


@pytest.mark.parametrize(
    "name",
    [
        "pip",
        "setuptools",
        "__pycache__",
        "example-1.0.dist-info",
    ],
)
def test_existing_package_directory(
    installation, name
):
    (
        site_packages(installation) / name
    ).mkdir()

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_dangling_site_packages_symlink(installation):
    path = (
        site_packages(installation)
        / "unexpected.pth"
    )

    path.symlink_to("/nonexistent")

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


@pytest.mark.parametrize(
    "name",
    [
        "pip",
        "pip3",
        "unknown",
        "sitecustomize.py",
        "ensurepip.py",
    ],
)
def test_unexpected_executable(installation, name):
    path = (
        environment_root(installation)
        / "bin"
        / name
    )

    path.write_bytes(b"# unexpected\n")

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


@pytest.mark.parametrize(
    "name",
    [
        "unexpected",
        "sitecustomize.py",
        "python.zip",
    ],
)
def test_unexpected_root_entry(installation, name):
    (
        environment_root(installation) / name
    ).touch()

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_unexpected_library_content(installation):
    (
        site_packages(installation).parent
        / "sitecustomize.py"
    ).touch()

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_valid_python_alias(installation):
    path = (
        environment_root(installation)
        / "bin"
        / "python3"
    )

    path.symlink_to("python")

    assert verify(
        installation
    ).empty_environment_verified


def test_invalid_python_alias(installation):
    path = (
        environment_root(installation)
        / "bin"
        / "python3"
    )

    path.symlink_to("/bin/sh")

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_valid_lib64_alias(installation):
    (
        environment_root(installation)
        / "lib64"
    ).symlink_to("lib")

    assert verify(
        installation
    ).empty_environment_verified


def test_invalid_lib64_alias(installation):
    (
        environment_root(installation)
        / "lib64"
    ).symlink_to("/tmp")

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_regular_activation_file(installation):
    (
        environment_root(installation)
        / "bin"
        / "activate"
    ).write_bytes(b"# fixture\n")

    assert verify(
        installation
    ).empty_environment_verified


def test_activation_symlink(installation):
    (
        environment_root(installation)
        / "bin"
        / "activate"
    ).symlink_to("/bin/sh")

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_activation_hardlink(installation, tmp_path):
    target = tmp_path / "external"
    target.write_bytes(b"preserve")

    os.link(
        target,
        environment_root(installation)
        / "bin"
        / "activate",
    )

    with pytest.raises(BootstrapSecurityError):
        verify(installation)

    assert target.read_bytes() == b"preserve"


def test_oversized_activation_file(installation):
    (
        environment_root(installation)
        / "bin"
        / "activate"
    ).write_bytes(b"x" * (128 * 1024 + 1))

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_valid_include_directory(installation):
    version = ".".join(
        str(value)
        for value in sys.version_info[:2]
    )

    (
        environment_root(installation)
        / "include"
        / ("python" + version)
    ).mkdir(parents=True)

    assert verify(
        installation
    ).empty_environment_verified


def test_unsafe_include_directory(installation):
    (
        environment_root(installation)
        / "include"
    ).symlink_to("/tmp")

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_unexpected_include_content(installation):
    include = (
        environment_root(installation)
        / "include"
    )

    include.mkdir()

    (include / "unexpected").touch()

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_valid_gitignore(installation):
    (
        environment_root(installation)
        / ".gitignore"
    ).write_bytes(b"*\n")

    assert verify(
        installation
    ).empty_environment_verified


def test_gitignore_symlink(installation):
    (
        environment_root(installation)
        / ".gitignore"
    ).symlink_to("/tmp")

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_missing_environment_config(installation):
    (
        environment_root(installation)
        / "pyvenv.cfg"
    ).unlink()

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_version_mismatch(installation, monkeypatch):
    original = module.verify_python_environment

    def changed(*args, **kwargs):
        return replace(
            original(*args, **kwargs),
            version=(3, 99, 0),
        )

    monkeypatch.setattr(
        module,
        "verify_python_environment",
        changed,
    )

    with pytest.raises(
        BootstrapSecurityError,
        match="version mismatch",
    ):
        verify(installation)


def test_interpreter_measurement_changed(
    installation, monkeypatch
):
    measurements = iter(
        ["a" * 64, "b" * 64]
    )

    monkeypatch.setattr(
        module,
        "measure_base_interpreter",
        lambda path: next(measurements),
    )

    with pytest.raises(
        BootstrapSecurityError,
        match="interpreter changed",
    ):
        verify(installation)


def test_environment_changed(
    installation, monkeypatch
):
    original = module.measure_base_interpreter

    def changed(path):
        (
            site_packages(installation)
            / "unexpected.pth"
        ).touch()

        return original(path)

    monkeypatch.setattr(
        module,
        "measure_base_interpreter",
        changed,
    )

    with pytest.raises(BootstrapSecurityError):
        verify(installation)


def test_untrusted_interpreter_directory(tmp_path):
    path = tmp_path / "python"

    path.write_bytes(b"fixture")
    path.chmod(0o755)

    with pytest.raises(BootstrapSecurityError):
        measure_base_interpreter(path)


def test_relative_interpreter_path():
    with pytest.raises(BootstrapSecurityError):
        measure_base_interpreter(
            Path("python")
        )


def test_interpreter_size_limit(monkeypatch):
    monkeypatch.setattr(
        module,
        "MAX_INTERPRETER_BYTES",
        1,
    )

    with pytest.raises(BootstrapSecurityError):
        measure_base_interpreter(
            resolve_base_python()
        )


def test_no_execution_or_network(
    installation, monkeypatch
):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail(
            "Execution or network prohibited."
        )

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    verify(installation)


def test_read_only_verification(installation):
    root = environment_root(installation)

    def snapshot():
        return {
            str(path): (
                path.lstat().st_mtime_ns,
                path.lstat().st_ctime_ns,
            )
            for path in root.rglob("*")
        }

    before = snapshot()

    verify(installation)

    assert snapshot() == before


def test_runtime_preserved(installation, tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    marker = runtime / "settings.json"
    marker.write_bytes(b"preserve")

    verify(installation)

    assert marker.read_bytes() == b"preserve"


from io import BytesIO, StringIO
import base64
import csv
import zipfile

REQUIREMENTS = b"example==1.0\n"

def create_wheel(root):
    prefix = "example-1.0.dist-info"

    files = {
        prefix + "/METADATA": (
            b"Metadata-Version: 2.1\n"
            b"Name: example\n"
            b"Version: 1.0\n"
            b"Requires-Python: >=3.11\n\n"
        ),
        prefix + "/WHEEL": (
            b"Wheel-Version: 1.0\n"
            b"Root-Is-Purelib: true\n"
            b"Tag: py3-none-any\n\n"
        ),
        "example/__init__.py": b"# fixture\n",
    }

    rows = []

    for name, content in files.items():
        digest = base64.urlsafe_b64encode(
            hashlib.sha256(content).digest()
        ).decode("ascii").rstrip("=")

        rows.append([
            name,
            "sha256=" + digest,
            str(len(content)),
        ])

    record = prefix + "/RECORD"

    rows.append([record, "", ""])

    output = StringIO(newline="")

    csv.writer(
        output,
        lineterminator="\n",
    ).writerows(rows)

    files[record] = output.getvalue().encode(
        "utf-8"
    )

    buffer = BytesIO()

    with zipfile.ZipFile(
        buffer, "w"
    ) as archive:
        for name, content in files.items():
            archive.writestr(name, content)

    raw = buffer.getvalue()

    path = root / (
        "example-1.0-py3-none-any.whl"
    )

    path.write_bytes(raw)
    path.chmod(0o600)

    return (
        "example==1.0 --hash=sha256:"
        + hashlib.sha256(raw).hexdigest()
        + "\n"
    ).encode("ascii")


@pytest.fixture
def installation(tmp_path):
    program = tmp_path / "speedy_oscam_build"
    program.mkdir()

    (program / "requirements.txt").write_bytes(
        REQUIREMENTS
    )

    environment = program / ".venv"
    binary = environment / "bin"

    binary.mkdir(parents=True)

    base = resolve_base_python()

    version = ".".join(
        str(value)
        for value in sys.version_info[:3]
    )

    short_version = ".".join(
        str(value)
        for value in sys.version_info[:2]
    )

    (
        environment
        / "lib"
        / ("python" + short_version)
        / "site-packages"
    ).mkdir(parents=True)

    (environment / "pyvenv.cfg").write_text(
        f"home = {base.parent}\n"
        f"version = {version}\n"
        "include-system-site-packages = false\n",
        encoding="utf-8",
    )

    (binary / "python").symlink_to(base)

    wheels = tmp_path / "wheelhouse"
    wheels.mkdir(mode=0o700)

    control = tmp_path / "installer control"
    control.mkdir(mode=0o700)

    lock = create_wheel(wheels)

    return program, wheels, control, lock

