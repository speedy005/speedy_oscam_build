from dataclasses import replace
from io import BytesIO, StringIO
import base64
import csv
import hashlib
import os
import sys
import zipfile

import pytest

from installer import offline_installation as module

from installer.offline_installation import (
    OfflineInstallationError,
    plan_offline_installation,
)

from installer.python_environment import (
    resolve_base_python,
)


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


def plan(installation, **kwargs):
    return plan_offline_installation(
        *installation,
        **kwargs,
    )


def test_complete_plan(installation):
    result = plan(installation)

    assert result.offline_only is True
    assert result.hashes_required is True
    assert result.binary_packages_only is True
    assert result.dependency_resolution_disabled is True

    assert result.installation_authorized is False
    assert result.network_authorized is False
    assert result.execution_performed is False
    assert result.lock_materialized is False
    assert result.release_authentication_verified is False
    assert result.environment_execution_verified is False


@pytest.mark.parametrize(
    "flag",
    [
        "--isolated",
        "--disable-pip-version-check",
        "--no-input",
        "--no-index",
        "--no-cache-dir",
        "--require-hashes",
        "--only-binary=:all:",
        "--no-deps",
        "--no-compile",
    ],
)
def test_required_command_flags(
    installation, flag
):
    result = plan(installation)

    assert flag in result.installation_command


@pytest.mark.parametrize(
    "flag",
    [
        "--index-url",
        "--extra-index-url",
        "--trusted-host",
        "--editable",
        "--upgrade",
        "--user",
        "--target",
        "--prefix",
    ],
)
def test_forbidden_command_flags(
    installation, flag
):
    result = plan(installation)

    assert flag not in result.installation_command


def test_own_interpreter(installation):
    result = plan(installation)

    expected = (
        installation[0]
        / ".venv"
        / "bin"
        / "python"
    )

    assert result.interpreter == expected

    assert result.installation_command[:5] == (
        str(expected), "-I", "-B", "-m", "pip"
    )


def test_local_wheel_source(installation):
    result = plan(installation)

    command = result.installation_command
    index = command.index("--find-links")

    assert command[index + 1] == (
        installation[1].as_uri()
    )


def test_lock_destination(installation):
    result = plan(installation)

    expected = (
        installation[2] / "requirements.lock"
    )

    assert result.lock_path == expected

    assert result.installation_command[-2:] == (
        "-r", str(expected)
    )

    assert not expected.exists()


def test_canonical_lock(installation):
    result = plan(installation)

    assert result.lock_content == installation[3]

    assert result.lock_sha256 == hashlib.sha256(
        result.lock_content
    ).hexdigest()


def test_verification_command(installation):
    result = plan(installation)

    assert result.verification_command == (
        str(result.interpreter),
        "-I",
        "-B",
        "-m",
        "pip",
        "--isolated",
        "--disable-pip-version-check",
        "check",
    )


def test_isolated_environment(
    installation, monkeypatch
):
    monkeypatch.setenv(
        "PIP_INDEX_URL",
        "https://example.com/simple",
    )

    monkeypatch.setenv(
        "PYTHONPATH",
        "/tmp/untrusted",
    )

    result = plan(installation)

    environment = dict(
        result.execution_environment
    )

    assert environment["PIP_NO_INDEX"] == "1"
    assert environment["PIP_NO_CACHE_DIR"] == "1"
    assert environment["PIP_CONFIG_FILE"] == "/dev/null"

    assert "PIP_INDEX_URL" not in environment
    assert "PYTHONPATH" not in environment
    assert "PYTHONHOME" not in environment


def test_missing_environment(installation):
    program, _, _, _ = installation

    (
        program / ".venv" / "pyvenv.cfg"
    ).unlink()

    with pytest.raises(OfflineInstallationError):
        plan(installation)


def test_modified_wheel(installation):
    _, wheels, _, _ = installation

    next(wheels.iterdir()).write_bytes(
        b"modified"
    )

    with pytest.raises(OfflineInstallationError):
        plan(installation)


def test_invalid_lock(installation):
    program, wheels, control, _ = installation

    with pytest.raises(OfflineInstallationError):
        plan((
            program, wheels, control, b"invalid"
        ))


def test_existing_lock_preserved(installation):
    _, _, control, _ = installation

    path = control / "requirements.lock"
    path.write_bytes(b"preserve")

    with pytest.raises(
        OfflineInstallationError,
        match="already exists",
    ):
        plan(installation)

    assert path.read_bytes() == b"preserve"


def test_dangling_lock_symlink(installation):
    _, _, control, _ = installation

    path = control / "requirements.lock"

    path.symlink_to(
        control / "missing"
    )

    with pytest.raises(OfflineInstallationError):
        plan(installation)

    assert path.is_symlink()


def test_unsafe_control_permissions(installation):
    _, _, control, _ = installation

    control.chmod(0o755)

    with pytest.raises(OfflineInstallationError):
        plan(installation)


def test_unsafe_wheel_permissions(installation):
    _, wheels, _, _ = installation

    wheels.chmod(0o755)

    with pytest.raises(OfflineInstallationError):
        plan(installation)


def test_control_symlink(installation, tmp_path):
    program, wheels, control, lock = installation

    alias = tmp_path / "alias"
    alias.symlink_to(control)

    with pytest.raises(OfflineInstallationError):
        plan((program, wheels, alias, lock))


@pytest.mark.parametrize(
    "first,second",
    [(0, 1), (0, 2), (1, 2)],
)
def test_overlapping_paths(
    installation, first, second
):
    arguments = list(installation)

    arguments[second] = arguments[first]

    with pytest.raises(
        OfflineInstallationError,
        match="overlap",
    ):
        plan(tuple(arguments))


@pytest.mark.parametrize(
    "path",
    [
        None,
        "",
        "relative",
        123,
    ],
)
def test_invalid_path(installation, path):
    _, wheels, control, lock = installation

    with pytest.raises(OfflineInstallationError):
        plan((path, wheels, control, lock))


@pytest.mark.parametrize(
    "callback",
    [False, 123, "invalid"],
)
def test_invalid_progress(
    installation, callback
):
    with pytest.raises(OfflineInstallationError):
        plan(
            installation,
            progress=callback,
        )


def test_target_version_mismatch(
    installation, monkeypatch
):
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
        OfflineInstallationError,
        match="version mismatch",
    ):
        plan(installation)


@pytest.mark.parametrize(
    "field",
    [
        "package_hashes_verified",
        "wheel_metadata_verified",
        "compatibility_verified",
        "record_contents_verified",
        "dependency_closure_verified",
    ],
)
def test_incomplete_package_verification(
    installation, monkeypatch, field
):
    original = module.verify_package_set

    def changed(*args, **kwargs):
        return replace(
            original(*args, **kwargs),
            **{field: False},
        )

    monkeypatch.setattr(
        module,
        "verify_package_set",
        changed,
    )

    with pytest.raises(
        OfflineInstallationError,
        match="Incomplete package verification",
    ):
        plan(installation)


def test_requirements_changed(installation):
    program, _, _, _ = installation

    def progress(stage, current, total):
        if stage == "wheel_storage_revalidation":
            (
                program / "requirements.txt"
            ).write_bytes(
                b"example==2.0\n"
            )

    with pytest.raises(
        OfflineInstallationError,
        match="Requirements changed",
    ):
        plan(
            installation,
            progress=progress,
        )


def test_control_directory_changed(installation):
    _, _, control, _ = installation

    def progress(stage, current, total):
        if stage == "wheel_storage_revalidation":
            (control / "unexpected").write_bytes(
                b"changed"
            )

    with pytest.raises(
        OfflineInstallationError,
        match="Control directory changed",
    ):
        plan(
            installation,
            progress=progress,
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

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )

    monkeypatch.setattr(
        os, "system", forbidden
    )

    monkeypatch.setattr(
        socket, "create_connection", forbidden
    )

    plan(installation)


def test_no_files_created(installation):
    program, wheels, control, _ = installation

    def snapshot():
        return tuple(
            sorted(
                str(path)
                for root in (
                    program, wheels, control
                )
                for path in root.rglob("*")
            )
        )

    before = snapshot()

    plan(installation)

    assert snapshot() == before
    assert list(control.iterdir()) == []


def test_runtime_preserved(
    installation, tmp_path
):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    marker = runtime / "settings.json"
    marker.write_bytes(b"preserve")

    plan(installation)

    assert marker.read_bytes() == b"preserve"


def test_progress_forwarded(installation):
    events = []

    plan(
        installation,
        progress=lambda *event: events.append(event),
    )

    assert events[0][0] == (
        "dependency_lock_verification"
    )

    assert events[-1][0] == (
        "wheel_storage_revalidation"
    )
