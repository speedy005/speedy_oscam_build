from pathlib import Path
import hashlib
import os
import stat

import pytest

from installer.installation_session import (
    InstallationSessionError,
    SESSION_LOCK,
    prepare_installation_session,
)


def session(installation, **kwargs):
    return prepare_installation_session(
        *installation,
        **kwargs,
    )


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_complete_session(installation):
    with session(installation) as result:
        assert result.lock_materialized is True
        assert result.wheel_snapshot_verified is True
        assert result.installation_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False
        assert result.plan.installation_authorized is False


def test_private_directories(installation):
    with session(installation) as result:
        assert mode(result.root) == 0o700
        assert mode(result.wheel_root) == 0o700
        assert mode(result.lock_path.parent) == 0o700


def test_private_files(installation):
    with session(installation) as result:
        assert mode(result.lock_path) == 0o600

        for path in result.wheel_root.iterdir():
            assert mode(path) == 0o600
            assert path.stat().st_nlink == 1


def test_lock_contents(installation):
    with session(installation) as result:
        assert result.lock_path.read_bytes() == installation[3]

        assert hashlib.sha256(
            result.lock_path.read_bytes()
        ).hexdigest() == result.lock_sha256


def test_independent_wheel_copy(installation):
    original = next(installation[1].iterdir())

    with session(installation) as result:
        copied = result.wheel_root / original.name

        assert copied.read_bytes() == original.read_bytes()
        assert not os.path.samefile(original, copied)


def test_command_uses_snapshot(installation):
    with session(installation) as result:
        command = result.plan.installation_command

        index = command.index("--find-links")

        assert command[index + 1] == result.wheel_root.as_uri()
        assert command[-1] == str(result.lock_path)
        assert installation[1].as_uri() not in command


def test_cleanup_after_success(installation):
    with session(installation) as result:
        root = result.root
        assert root.exists()

    assert not root.exists()


def test_cleanup_after_exception(installation):
    with pytest.raises(RuntimeError, match="fixture"):
        with session(installation) as result:
            root = result.root
            raise RuntimeError("fixture")

    assert not root.exists()


def test_persistent_lock_file(installation):
    with session(installation):
        pass

    lock = installation[2] / SESSION_LOCK

    assert lock.is_file()
    assert mode(lock) == 0o600
    assert lock.stat().st_size == 0


def test_parallel_session_rejected(installation):
    with session(installation):
        with pytest.raises(
            InstallationSessionError,
            match="already active",
        ):
            with session(installation):
                pytest.fail("Parallel session admitted.")


def test_lock_released_after_success(installation):
    with session(installation):
        pass

    with session(installation) as result:
        assert result.root.exists()


def test_lock_released_after_error(installation):
    with pytest.raises(RuntimeError):
        with session(installation):
            raise RuntimeError("fixture")

    with session(installation):
        pass


def test_unsafe_lock_mode(installation):
    lock = installation[2] / SESSION_LOCK

    lock.touch()
    lock.chmod(0o644)

    with pytest.raises(InstallationSessionError):
        with session(installation):
            pytest.fail("Unsafe lock accepted.")


def test_lock_symlink_rejected(installation, tmp_path):
    target = tmp_path / "external"
    target.write_bytes(b"preserve")

    lock = installation[2] / SESSION_LOCK
    lock.symlink_to(target)

    with pytest.raises(InstallationSessionError):
        with session(installation):
            pytest.fail("Symlink accepted.")

    assert target.read_bytes() == b"preserve"


def test_nonempty_lock_rejected(installation):
    lock = installation[2] / SESSION_LOCK

    lock.write_bytes(b"preserve")
    lock.chmod(0o600)

    with pytest.raises(InstallationSessionError):
        with session(installation):
            pytest.fail("Nonempty lock accepted.")

    assert lock.read_bytes() == b"preserve"


def test_hardlinked_lock_rejected(installation, tmp_path):
    target = tmp_path / "external"
    target.touch()
    target.chmod(0o600)

    os.link(
        target,
        installation[2] / SESSION_LOCK,
    )

    with pytest.raises(InstallationSessionError):
        with session(installation):
            pytest.fail("Hardlinked lock accepted.")


def test_modified_source_wheel(installation):
    wheel = next(installation[1].iterdir())
    wheel.write_bytes(b"modified")

    with pytest.raises(InstallationSessionError):
        with session(installation):
            pytest.fail("Modified wheel accepted.")


def test_changed_source_during_snapshot(installation):
    def progress(stage, current, total):
        if stage == "wheel_snapshot" and current == 0:
            next(installation[1].iterdir()).write_bytes(
                b"modified"
            )

    with pytest.raises(InstallationSessionError):
        with session(installation, progress=progress):
            pytest.fail("Modified wheel accepted.")

    assert not list(
        installation[2].glob("session-*")
    )


def test_added_source_during_snapshot(installation):
    def progress(stage, current, total):
        if stage == "wheel_snapshot" and current == 0:
            (installation[1] / "unexpected").touch()

    with pytest.raises(InstallationSessionError):
        with session(installation, progress=progress):
            pytest.fail("Unexpected file accepted.")


def test_snapshot_tampering_rejected(installation):
    def progress(stage, current, total):
        if stage == "snapshot_verification":
            root = next(
                installation[2].glob("session-*")
            )

            wheel = next(
                (root / "wheelhouse").iterdir()
            )

            wheel.write_bytes(b"modified")

    with pytest.raises(InstallationSessionError):
        with session(installation, progress=progress):
            pytest.fail("Modified snapshot accepted.")


def test_lock_tampering_rejected(installation):
    def progress(stage, current, total):
        if stage == "session_final_verification":
            root = next(
                installation[2].glob("session-*")
            )

            (
                root / "documents" / "requirements.lock"
            ).write_bytes(b"modified")

    with pytest.raises(InstallationSessionError):
        with session(installation, progress=progress):
            pytest.fail("Modified lock accepted.")


def test_existing_lock_destination_preserved(installation):
    def progress(stage, current, total):
        if stage == "lock_materialization":
            root = next(
                installation[2].glob("session-*")
            )

            (
                root / "documents" / "requirements.lock"
            ).write_bytes(b"existing")

    with pytest.raises(InstallationSessionError):
        with session(installation, progress=progress):
            pytest.fail("Existing destination accepted.")


@pytest.mark.parametrize(
    "callback",
    [False, 123, "invalid", []],
)
def test_invalid_callback(installation, callback):
    with pytest.raises(InstallationSessionError):
        with session(installation, progress=callback):
            pytest.fail("Invalid callback accepted.")


def test_progress_sequence(installation):
    events = []

    with session(
        installation,
        progress=lambda *event: events.append(event),
    ):
        pass

    assert events[-5:] == [
        ("wheel_snapshot", 0, 1),
        ("wheel_snapshot", 1, 1),
        ("snapshot_verification", None, None),
        ("lock_materialization", None, None),
        ("session_final_verification", None, None),
    ]


def test_no_execution_or_network(
    installation, monkeypatch
):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    with session(installation):
        pass


def test_program_preserved(installation):
    program = installation[0]

    before = {
        str(path): path.read_bytes()
        for path in program.rglob("*")
        if path.is_file() and not path.is_symlink()
    }

    with session(installation):
        pass

    after = {
        str(path): path.read_bytes()
        for path in program.rglob("*")
        if path.is_file() and not path.is_symlink()
    }

    assert before == after


def test_runtime_preserved(installation, tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    marker = runtime / "settings.json"
    marker.write_bytes(b"preserve")

    with session(installation):
        pass

    assert marker.read_bytes() == b"preserve"


def test_original_wheel_preserved(installation):
    wheel = next(installation[1].iterdir())

    before = wheel.read_bytes()
    timestamp = wheel.stat().st_mtime_ns

    with session(installation):
        pass

    assert wheel.read_bytes() == before
    assert wheel.stat().st_mtime_ns == timestamp


from io import BytesIO, StringIO
import base64
import csv
import sys
import zipfile
from installer.python_environment import resolve_base_python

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

