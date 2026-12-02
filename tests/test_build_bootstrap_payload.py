from pathlib import Path
from io import BytesIO, StringIO
import base64
import csv
import hashlib
import os
import zipfile

import pytest

from installer import bootstrap_payload as module

from installer.bootstrap_payload import (
    BootstrapPayloadError,
    inspect_bootstrap_inventory,
    verify_bootstrap_snapshot,
)


def create_wheel(
    root,
    name="pip",
    version="25.1.1",
    *,
    invalid_record=False,
    tag="py3-none-any",
):
    prefix = f"{name}-{version}.dist-info"

    files = {
        prefix + "/METADATA": (
            "Metadata-Version: 2.1\n"
            f"Name: {name}\n"
            f"Version: {version}\n"
            "Requires-Python: >=3.11\n\n"
        ).encode("ascii"),

        prefix + "/WHEEL": (
            "Wheel-Version: 1.0\n"
            "Root-Is-Purelib: true\n"
            f"Tag: {tag}\n\n"
        ).encode("ascii"),

        name + "/__init__.py": (
            b"raise RuntimeError('must not execute')\n"
        ),
    }

    rows = []

    for filename, content in files.items():
        digest = base64.urlsafe_b64encode(
            hashlib.sha256(content).digest()
        ).decode("ascii").rstrip("=")

        rows.append([
            filename,
            "sha256=" + digest,
            str(len(content)),
        ])

    record = prefix + "/RECORD"

    rows.append([record, "", ""])

    if invalid_record:
        rows[0][1] = "sha256=invalid"

    output = StringIO(newline="")

    csv.writer(
        output,
        lineterminator="\n",
    ).writerows(rows)

    files[record] = output.getvalue().encode("utf-8")

    buffer = BytesIO()

    with zipfile.ZipFile(buffer, "w") as archive:
        for filename, content in files.items():
            archive.writestr(filename, content)

    raw = buffer.getvalue()

    path = root / f"{name}-{version}-{tag}.whl"

    path.write_bytes(raw)
    path.chmod(0o600)

    return path.name, hashlib.sha256(raw).hexdigest()


@pytest.fixture
def payload(tmp_path):
    root = tmp_path / "bootstrap"
    root.mkdir(mode=0o700)

    expected = dict([
        create_wheel(root)
    ])

    return root, expected


def inspect(payload):
    return inspect_bootstrap_inventory(
        payload[0],
        system_owned=False,
    )


def verify(payload):
    return verify_bootstrap_snapshot(*payload)


def test_valid_inventory(payload):
    result = inspect(payload)

    assert result.integrity_measured is True
    assert result.system_ownership_verified is False
    assert result.authenticity_verified is False
    assert result.bootstrap_authorized is False
    assert result.installation_authorized is False
    assert result.network_authorized is False


def test_valid_snapshot(payload):
    result = verify(payload)

    assert result.expected_hashes_matched is True
    assert result.wheel_contents_verified is True
    assert result.authenticity_verified is False
    assert result.bootstrap_authorized is False
    assert result.installation_authorized is False
    assert result.network_authorized is False
    assert result.execution_performed is False


def test_pip_identity(payload):
    wheel = inspect(payload).wheels[0]

    assert wheel.name == "pip"
    assert wheel.version == "25.1.1"
    assert wheel.sha256 == payload[1][wheel.path.name]


def test_total_bytes(payload):
    result = inspect(payload)

    assert result.total_bytes == sum(
        wheel.size for wheel in result.wheels
    )


def test_optional_setuptools(payload):
    root, expected = payload

    expected.update([
        create_wheel(
            root,
            name="setuptools",
            version="80.1.0",
        )
    ])

    result = verify(payload)

    assert tuple(
        wheel.name
        for wheel in result.inventory.wheels
    ) == ("pip", "setuptools")


def test_missing_pip(payload):
    root, _ = payload

    next(root.iterdir()).unlink()

    create_wheel(
        root,
        name="setuptools",
        version="80.1.0",
    )

    with pytest.raises(
        BootstrapPayloadError,
        match="pip wheel missing",
    ):
        inspect(payload)


def test_empty_inventory(payload):
    next(payload[0].iterdir()).unlink()

    with pytest.raises(BootstrapPayloadError):
        inspect(payload)


def test_duplicate_pip(payload):
    create_wheel(
        payload[0],
        version="25.2.0",
    )

    with pytest.raises(
        BootstrapPayloadError,
        match="Duplicate",
    ):
        inspect(payload)


def test_unexpected_package(payload):
    create_wheel(
        payload[0],
        name="example",
        version="1.0",
    )

    with pytest.raises(BootstrapPayloadError):
        inspect(payload)


def test_unexpected_file(payload):
    (payload[0] / "unexpected.txt").touch()

    with pytest.raises(BootstrapPayloadError):
        inspect(payload)


def test_wrong_hash(payload):
    root, expected = payload

    changed = {
        filename: "f" * 64
        for filename in expected
    }

    with pytest.raises(
        BootstrapPayloadError,
        match="SHA256 mismatch",
    ):
        verify_bootstrap_snapshot(root, changed)


def test_missing_expected_wheel(payload):
    root, expected = payload

    expected["setuptools-80.1.0-py3-none-any.whl"] = (
        "a" * 64
    )

    with pytest.raises(
        BootstrapPayloadError,
        match="wheel set mismatch",
    ):
        verify(payload)


def test_unexpected_actual_wheel(payload):
    create_wheel(
        payload[0],
        name="setuptools",
        version="80.1.0",
    )

    with pytest.raises(
        BootstrapPayloadError,
        match="wheel set mismatch",
    ):
        verify(payload)


def test_modified_wheel(payload):
    next(payload[0].iterdir()).write_bytes(
        b"modified"
    )

    with pytest.raises(BootstrapPayloadError):
        verify(payload)


def test_invalid_record(payload):
    root, _ = payload

    expected = dict([
        create_wheel(
            root,
            invalid_record=True,
        )
    ])

    with pytest.raises(BootstrapPayloadError):
        verify_bootstrap_snapshot(root, expected)


def test_incompatible_wheel(payload):
    root, _ = payload

    next(root.iterdir()).unlink()

    expected = dict([
        create_wheel(
            root,
            tag="cp299-cp299-linux_x86_64",
        )
    ])

    with pytest.raises(BootstrapPayloadError):
        verify_bootstrap_snapshot(root, expected)


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        [],
        "invalid",
        123,
    ],
)
def test_invalid_expected_hashes(payload, value):
    with pytest.raises(BootstrapPayloadError):
        verify_bootstrap_snapshot(
            payload[0],
            value,
        )


@pytest.mark.parametrize(
    "digest",
    [
        "",
        "a" * 63,
        "g" * 64,
        "A" * 64,
        "0" * 64,
        None,
    ],
)
def test_invalid_digest(payload, digest):
    root, expected = payload

    filename = next(iter(expected))

    with pytest.raises(BootstrapPayloadError):
        verify_bootstrap_snapshot(
            root,
            {filename: digest},
        )


@pytest.mark.parametrize(
    "filename",
    [
        "../pip.whl",
        "/tmp/pip.whl",
        "pip.tar.gz",
        "",
    ],
)
def test_invalid_filename(payload, filename):
    with pytest.raises(BootstrapPayloadError):
        verify_bootstrap_snapshot(
            payload[0],
            {filename: "a" * 64},
        )


@pytest.mark.parametrize(
    "mode",
    [0o644, 0o666, 0o700, 0o400],
)
def test_unsafe_file_permissions(payload, mode):
    next(payload[0].iterdir()).chmod(mode)

    with pytest.raises(BootstrapPayloadError):
        inspect(payload)


def test_unsafe_directory_permissions(payload):
    payload[0].chmod(0o755)

    with pytest.raises(BootstrapPayloadError):
        inspect(payload)


def test_symlink_wheel(payload, tmp_path):
    path = next(payload[0].iterdir())

    target = tmp_path / "external"
    target.write_bytes(path.read_bytes())

    path.unlink()
    path.symlink_to(target)

    with pytest.raises(BootstrapPayloadError):
        inspect(payload)


def test_hardlinked_wheel(payload, tmp_path):
    path = next(payload[0].iterdir())

    os.link(
        path,
        tmp_path / "external",
    )

    with pytest.raises(BootstrapPayloadError):
        inspect(payload)


def test_symlink_directory(payload, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(payload[0])

    with pytest.raises(BootstrapPayloadError):
        inspect_bootstrap_inventory(
            alias,
            system_owned=False,
        )


def test_system_ownership_required(payload):
    with pytest.raises(BootstrapPayloadError):
        inspect_bootstrap_inventory(
            payload[0],
            system_owned=True,
        )


def test_wheel_count_limit(payload, monkeypatch):
    monkeypatch.setattr(
        module,
        "MAX_BOOTSTRAP_WHEELS",
        1,
    )

    create_wheel(
        payload[0],
        name="setuptools",
        version="80.1.0",
    )

    with pytest.raises(BootstrapPayloadError):
        inspect(payload)


def test_total_size_limit(payload, monkeypatch):
    monkeypatch.setattr(
        module,
        "MAX_BOOTSTRAP_BYTES",
        1,
    )

    with pytest.raises(BootstrapPayloadError):
        inspect(payload)


def test_wheel_size_limit(payload, monkeypatch):
    monkeypatch.setattr(
        module,
        "MAX_WHEEL_BYTES",
        1,
    )

    with pytest.raises(BootstrapPayloadError):
        inspect(payload)


@pytest.mark.parametrize(
    "path",
    [None, "", "relative", Path("relative"), Path("/")],
)
def test_invalid_root(path):
    with pytest.raises(BootstrapPayloadError):
        inspect_bootstrap_inventory(path)


@pytest.mark.parametrize(
    "policy",
    [None, 1, "true", []],
)
def test_invalid_ownership_policy(payload, policy):
    with pytest.raises(BootstrapPayloadError):
        inspect_bootstrap_inventory(
            payload[0],
            system_owned=policy,
        )


def test_snapshot_revalidated(payload, monkeypatch):
    original = module.inspect_bootstrap_inventory
    calls = []

    def tracked(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(
        module,
        "inspect_bootstrap_inventory",
        tracked,
    )

    verify(payload)

    assert len(calls) == 2


def test_changed_snapshot(payload, monkeypatch):
    original = module.verify_wheel_record

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)

        next(payload[0].iterdir()).write_bytes(
            b"changed"
        )

        return result

    monkeypatch.setattr(
        module,
        "verify_wheel_record",
        changed,
    )

    with pytest.raises(BootstrapPayloadError):
        verify(payload)


def test_no_execution_or_network(payload, monkeypatch):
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

    verify(payload)


def test_read_only_verification(payload):
    path = next(payload[0].iterdir())

    before = path.stat()
    content = path.read_bytes()

    verify(payload)

    after = path.stat()

    assert before.st_mtime_ns == after.st_mtime_ns
    assert before.st_ctime_ns == after.st_ctime_ns
    assert path.read_bytes() == content


# Protected bootstrap session integration tests.

import sys
import stat

from installer.bootstrap_session import (
    BootstrapSessionError,
    prepare_bootstrap_session,
)

from installer.python_environment import (
    resolve_base_python,
)


@pytest.fixture
def bootstrap_session_fixture(tmp_path, payload):
    program = tmp_path / "speedy_oscam_build"
    program.mkdir()

    (program / "requirements.txt").write_bytes(
        b"example==1.0\n"
    )

    environment = program / ".venv"
    binary = environment / "bin"

    binary.mkdir(parents=True)

    base = resolve_base_python()

    (binary / "python").symlink_to(base)

    version = ".".join(
        str(value)
        for value in sys.version_info[:3]
    )

    short = ".".join(
        str(value)
        for value in sys.version_info[:2]
    )

    (
        environment
        / "lib"
        / ("python" + short)
        / "site-packages"
    ).mkdir(parents=True)

    (environment / "pyvenv.cfg").write_text(
        f"home = {base.parent}\n"
        "include-system-site-packages = false\n"
        f"version = {version}\n",
        encoding="utf-8",
    )

    control = tmp_path / "control"
    control.mkdir(mode=0o700)

    return program, payload[0], control


def bootstrap_session(fixture, **kwargs):
    return prepare_bootstrap_session(
        *fixture,
        system_owned=False,
        **kwargs,
    )


def test_bootstrap_session_flags(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as result:
        assert result.snapshot_verified is True
        assert result.source_ownership_verified is False
        assert result.authenticity_verified is False
        assert result.bootstrap_authorized is False
        assert result.installation_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False


def test_bootstrap_session_permissions(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as result:
        assert stat.S_IMODE(
            result.root.stat().st_mode
        ) == 0o700

        assert stat.S_IMODE(
            result.wheel_root.stat().st_mode
        ) == 0o700

        for wheel in result.wheel_root.iterdir():
            assert stat.S_IMODE(
                wheel.stat().st_mode
            ) == 0o600

            assert wheel.stat().st_nlink == 1


def test_bootstrap_session_independent_copy(
    bootstrap_session_fixture,
):
    original = next(
        bootstrap_session_fixture[1].iterdir()
    )

    with bootstrap_session(
        bootstrap_session_fixture
    ) as result:
        copied = result.wheel_root / original.name

        assert copied.read_bytes() == original.read_bytes()
        assert not os.path.samefile(original, copied)


def test_bootstrap_session_cleanup(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as result:
        root = result.root
        assert root.exists()

    assert not root.exists()


def test_bootstrap_session_error_cleanup(
    bootstrap_session_fixture,
):
    with pytest.raises(RuntimeError, match="fixture"):
        with bootstrap_session(
            bootstrap_session_fixture
        ) as result:
            root = result.root
            raise RuntimeError("fixture")

    assert not root.exists()


def test_bootstrap_session_parallel_rejected(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ):
        with pytest.raises(BootstrapSessionError):
            with bootstrap_session(
                bootstrap_session_fixture
            ):
                pytest.fail("Parallel bootstrap admitted.")


def test_bootstrap_session_lock_released(
    bootstrap_session_fixture,
):
    for _ in range(2):
        with bootstrap_session(
            bootstrap_session_fixture
        ):
            pass


def test_bootstrap_session_modified_source(
    bootstrap_session_fixture,
):
    def progress(stage, current, total):
        if stage == "bootstrap_snapshot" and current == 0:
            next(
                bootstrap_session_fixture[1].iterdir()
            ).write_bytes(b"modified")

    with pytest.raises(BootstrapSessionError):
        with bootstrap_session(
            bootstrap_session_fixture,
            progress=progress,
        ):
            pytest.fail("Modified source accepted.")


def test_bootstrap_session_modified_snapshot(
    bootstrap_session_fixture,
):
    def progress(stage, current, total):
        if stage == "bootstrap_final_verification":
            root = next(
                bootstrap_session_fixture[2].glob(
                    "bootstrap-*"
                )
            )

            next(
                (root / "wheelhouse").iterdir()
            ).write_bytes(b"modified")

    with pytest.raises(BootstrapSessionError):
        with bootstrap_session(
            bootstrap_session_fixture,
            progress=progress,
        ):
            pytest.fail("Modified snapshot accepted.")

    assert not list(
        bootstrap_session_fixture[2].glob("bootstrap-*")
    )


def test_bootstrap_session_modified_environment(
    bootstrap_session_fixture,
):
    def progress(stage, current, total):
        if stage == "bootstrap_final_verification":
            root = bootstrap_session_fixture[0] / ".venv"

            (root / "unexpected.py").touch()

    with pytest.raises(BootstrapSessionError):
        with bootstrap_session(
            bootstrap_session_fixture,
            progress=progress,
        ):
            pytest.fail("Modified environment accepted.")


def test_bootstrap_session_unsafe_control(
    bootstrap_session_fixture,
):
    bootstrap_session_fixture[2].chmod(0o755)

    with pytest.raises(BootstrapSessionError):
        with bootstrap_session(
            bootstrap_session_fixture
        ):
            pytest.fail("Unsafe control directory accepted.")


@pytest.mark.parametrize(
    "first,second",
    [(0, 1), (0, 2), (1, 2)],
)
def test_bootstrap_session_overlapping_paths(
    bootstrap_session_fixture, first, second
):
    paths = list(bootstrap_session_fixture)
    paths[second] = paths[first]

    with pytest.raises(
        BootstrapSessionError,
        match="overlap",
    ):
        with prepare_bootstrap_session(
            *paths,
            system_owned=False,
        ):
            pytest.fail("Overlapping directories accepted.")


@pytest.mark.parametrize(
    "value",
    [False, 123, "invalid", []],
)
def test_bootstrap_session_invalid_progress(
    bootstrap_session_fixture, value
):
    with pytest.raises(BootstrapSessionError):
        with bootstrap_session(
            bootstrap_session_fixture,
            progress=value,
        ):
            pytest.fail("Invalid callback accepted.")


def test_bootstrap_session_progress(
    bootstrap_session_fixture,
):
    events = []

    with bootstrap_session(
        bootstrap_session_fixture,
        progress=lambda *event: events.append(event),
    ):
        pass

    assert events == [
        ("bootstrap_environment_verification", None, None),
        ("bootstrap_inventory_verification", None, None),
        ("bootstrap_snapshot", 0, 1),
        ("bootstrap_snapshot", 1, 1),
        ("bootstrap_payload_verification", None, None),
        ("bootstrap_final_verification", None, None),
    ]


def test_bootstrap_session_no_execution(
    bootstrap_session_fixture, monkeypatch
):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    with bootstrap_session(
        bootstrap_session_fixture
    ):
        pass


def test_bootstrap_session_original_preserved(
    bootstrap_session_fixture,
):
    wheel = next(
        bootstrap_session_fixture[1].iterdir()
    )

    before = wheel.read_bytes()
    timestamp = wheel.stat().st_mtime_ns

    with bootstrap_session(
        bootstrap_session_fixture
    ):
        pass

    assert wheel.read_bytes() == before
    assert wheel.stat().st_mtime_ns == timestamp


def test_bootstrap_session_runtime_preserved(
    bootstrap_session_fixture, tmp_path
):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    marker = runtime / "settings.json"
    marker.write_bytes(b"preserve")

    with bootstrap_session(
        bootstrap_session_fixture
    ):
        pass

    assert marker.read_bytes() == b"preserve"


# Deterministic offline bootstrap planning tests.

from dataclasses import replace

from installer.offline_bootstrap import (
    BOOTSTRAP_SCRIPT,
    OfflineBootstrapError,
    plan_offline_bootstrap,
)


def test_offline_bootstrap_flags(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_offline_bootstrap(session)

        assert result.offline_requested is True
        assert result.snapshot_revalidated is True
        assert result.dependency_resolution_disabled is True
        assert result.isolated_python_requested is True
        assert result.site_initialization_disabled is True
        assert result.authenticity_verified is False
        assert result.execution_environment_verified is False
        assert result.bootstrap_authorized is False
        assert result.installation_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False


def test_offline_bootstrap_interpreter(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_offline_bootstrap(session)

        assert result.command[0] == str(
            session.environment.interpreter
        )

        assert result.command[1:5] == (
            "-I", "-S", "-B", "-c"
        )


def test_offline_bootstrap_exact_wheel(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_offline_bootstrap(session)

        assert result.command[6] == str(
            result.pip_wheel
        )

        assert result.command[-1] == str(
            result.pip_wheel
        )

        assert result.pip_wheel.parent == (
            session.wheel_root
        )


def test_offline_bootstrap_digest(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_offline_bootstrap(session)

        assert result.pip_sha256 == (
            hashlib.sha256(
                result.pip_wheel.read_bytes()
            ).hexdigest()
        )


def test_offline_bootstrap_script_digest(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_offline_bootstrap(session)

        assert result.script_sha256 == (
            hashlib.sha256(
                BOOTSTRAP_SCRIPT.encode("utf-8")
            ).hexdigest()
        )


def test_offline_bootstrap_version(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_offline_bootstrap(session)

        assert result.pip_version == "25.1.1"


@pytest.mark.parametrize(
    "flag",
    [
        "--isolated",
        "--disable-pip-version-check",
        "--no-input",
        "--no-index",
        "--no-cache-dir",
        "--no-deps",
        "--only-binary=:all:",
        "--no-compile",
    ],
)
def test_offline_bootstrap_required_flags(
    bootstrap_session_fixture, flag
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_offline_bootstrap(session)

        assert flag in result.command


@pytest.mark.parametrize(
    "flag",
    [
        "--index-url",
        "--extra-index-url",
        "--trusted-host",
        "--find-links",
        "--upgrade",
        "--user",
        "ensurepip",
    ],
)
def test_offline_bootstrap_forbidden_flags(
    bootstrap_session_fixture, flag
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_offline_bootstrap(session)

        assert flag not in result.command


def test_offline_bootstrap_isolated_environment(
    bootstrap_session_fixture, monkeypatch
):
    monkeypatch.setenv(
        "PYTHONPATH", "/tmp/untrusted"
    )

    monkeypatch.setenv(
        "PIP_INDEX_URL",
        "https://example.com/simple",
    )

    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_offline_bootstrap(session)

        environment = dict(
            result.execution_environment
        )

        assert "PYTHONPATH" not in environment
        assert "PYTHONHOME" not in environment
        assert "PIP_INDEX_URL" not in environment

        assert environment["PIP_CONFIG_FILE"] == "/dev/null"
        assert environment["PIP_NO_INDEX"] == "1"
        assert environment["PIP_NO_CACHE_DIR"] == "1"


@pytest.mark.parametrize(
    "value",
    [None, {}, [], 123, "invalid"],
)
def test_offline_bootstrap_invalid_session(value):
    with pytest.raises(OfflineBootstrapError):
        plan_offline_bootstrap(value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("snapshot_verified", False),
        ("execution_performed", True),
        ("bootstrap_authorized", True),
        ("installation_authorized", True),
        ("network_authorized", True),
    ],
)
def test_offline_bootstrap_invalid_state(
    bootstrap_session_fixture, field, value
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        changed = replace(
            session,
            **{field: value},
        )

        with pytest.raises(OfflineBootstrapError):
            plan_offline_bootstrap(changed)


def test_offline_bootstrap_expired_session(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        pass

    with pytest.raises(OfflineBootstrapError):
        plan_offline_bootstrap(session)


def test_offline_bootstrap_modified_wheel(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        next(
            session.wheel_root.iterdir()
        ).write_bytes(b"modified")

        with pytest.raises(OfflineBootstrapError):
            plan_offline_bootstrap(session)


def test_offline_bootstrap_modified_environment(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        (
            session.environment.site_packages
            / "unexpected.pth"
        ).touch()

        with pytest.raises(OfflineBootstrapError):
            plan_offline_bootstrap(session)


def test_offline_bootstrap_wrong_snapshot_path(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        changed = replace(
            session,
            wheel_root=bootstrap_session_fixture[1],
        )

        with pytest.raises(OfflineBootstrapError):
            plan_offline_bootstrap(changed)


def test_offline_bootstrap_deterministic(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        first = plan_offline_bootstrap(session)
        second = plan_offline_bootstrap(session)

        assert first == second


def test_offline_bootstrap_no_execution(
    bootstrap_session_fixture, monkeypatch
):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        plan_offline_bootstrap(session)


def test_offline_bootstrap_no_new_files(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        before = sorted(
            str(path)
            for path in session.root.rglob("*")
        )

        plan_offline_bootstrap(session)

        after = sorted(
            str(path)
            for path in session.root.rglob("*")
        )

        assert before == after


def test_offline_bootstrap_optional_setuptools(
    bootstrap_session_fixture,
):
    create_wheel(
        bootstrap_session_fixture[1],
        name="setuptools",
        version="80.1.0",
    )

    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_offline_bootstrap(session)

        assert result.pip_wheel.name.startswith("pip-")

        assert not any(
            "setuptools" in argument
            for argument in result.command
        )


def test_offline_bootstrap_script_syntax():
    compile(
        BOOTSTRAP_SCRIPT,
        "<offline-bootstrap>",
        "exec",
    )


# Explicit bootstrap installation destination tests.

from installer.bootstrap_target import (
    BootstrapTargetError,
    validate_bootstrap_targets,
    plan_targeted_bootstrap,
)


def test_targeted_bootstrap_flags(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_targeted_bootstrap(session)

        assert result.explicit_prefix_requested is True
        assert result.static_target_paths_verified is True
        assert result.runtime_target_paths_verified is False
        assert result.network_isolation_verified is False
        assert result.authenticity_verified is False
        assert result.bootstrap_authorized is False
        assert result.installation_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False


def test_targeted_bootstrap_prefix(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_targeted_bootstrap(session)

        assert result.command.count("--prefix") == 1

        index = result.command.index("--prefix")

        assert result.command[index + 1] == str(
            session.environment.environment_root
        )


def test_targeted_bootstrap_exact_wheel(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_targeted_bootstrap(session)

        assert result.command[-1] == str(
            result.bootstrap.pip_wheel
        )


def test_targeted_bootstrap_paths(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_targeted_bootstrap(session)

        targets = result.targets
        root = session.environment.environment_root

        assert targets.environment_root == root
        assert targets.purelib == (
            session.environment.site_packages
        )
        assert targets.platlib == targets.purelib
        assert targets.scripts == root / "bin"
        assert targets.data == root
        assert targets.headers_root == root / "include"

        assert targets.static_paths_verified is True
        assert targets.runtime_scheme_verified is False
        assert targets.filesystem_isolation_verified is False
        assert targets.installation_authorized is False


@pytest.mark.parametrize(
    "version",
    [
        (3, 11, 0),
        (3, 12, 0),
        (3, 13, 0),
        (3, 14, 4),
        (3, 15, 0),
    ],
)
def test_static_bootstrap_version_paths(
    tmp_path, version
):
    root = tmp_path / ".venv"

    short = ".".join(
        str(value) for value in version[:2]
    )

    expected = (
        root
        / "lib"
        / ("python" + short)
        / "site-packages"
    )

    expected.mkdir(parents=True)
    (root / "bin").mkdir()

    result = validate_bootstrap_targets(
        root,
        version,
    )

    assert result.purelib == expected
    assert result.python_version == version
    assert result.runtime_scheme_verified is False


@pytest.mark.parametrize(
    "version",
    [
        None,
        "3.14.4",
        (3, 10, 0),
        (2, 7, 0),
        (4, 0, 0),
        (3, 14),
        (3, 14, -1),
        (3, 14, True),
        (3, 14, "4"),
        [3, 14, 4],
    ],
)
def test_invalid_bootstrap_target_version(
    tmp_path, version
):
    with pytest.raises(BootstrapTargetError):
        validate_bootstrap_targets(
            tmp_path / ".venv",
            version,
        )


@pytest.mark.parametrize(
    "root",
    [
        None,
        "",
        Path("relative"),
        Path("/"),
        Path("/tmp/not-a-venv"),
        Path("/tmp/../.venv"),
    ],
)
def test_invalid_bootstrap_target_root(root):
    with pytest.raises(BootstrapTargetError):
        validate_bootstrap_targets(
            root,
            tuple(sys.version_info[:3]),
        )


def test_missing_bootstrap_target(tmp_path):
    with pytest.raises(BootstrapTargetError):
        validate_bootstrap_targets(
            tmp_path / ".venv",
            tuple(sys.version_info[:3]),
        )


@pytest.mark.parametrize(
    "directory",
    ["bin", "lib", "site-packages"],
)
def test_bootstrap_target_symlink(
    bootstrap_session_fixture,
    tmp_path,
    directory,
):
    root = bootstrap_session_fixture[0] / ".venv"

    if directory == "site-packages":
        target = next(
            (root / "lib").glob(
                "python*/site-packages"
            )
        )
    else:
        target = root / directory

    original = target.with_name(
        target.name + "-original"
    )

    target.rename(original)

    external = tmp_path / "external"
    external.mkdir()

    target.symlink_to(
        external,
        target_is_directory=True,
    )

    with pytest.raises(BootstrapTargetError):
        validate_bootstrap_targets(
            root,
            tuple(sys.version_info[:3]),
        )


def test_bootstrap_target_headers_symlink(
    bootstrap_session_fixture,
    tmp_path,
):
    root = bootstrap_session_fixture[0] / ".venv"

    external = tmp_path / "external"
    external.mkdir()

    (root / "include").symlink_to(external)

    with pytest.raises(BootstrapTargetError):
        validate_bootstrap_targets(
            root,
            tuple(sys.version_info[:3]),
        )


def test_bootstrap_target_not_empty(
    bootstrap_session_fixture,
):
    root = bootstrap_session_fixture[0] / ".venv"

    site = next(
        (root / "lib").glob(
            "python*/site-packages"
        )
    )

    (site / "unexpected.pth").touch()

    with pytest.raises(BootstrapTargetError):
        validate_bootstrap_targets(
            root,
            tuple(sys.version_info[:3]),
        )


@pytest.mark.parametrize(
    "flag",
    [
        "--target",
        "--root",
        "--user",
        "--home",
        "--upgrade",
        "--index-url",
        "--extra-index-url",
    ],
)
def test_targeted_bootstrap_forbidden_options(
    bootstrap_session_fixture, flag
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        result = plan_targeted_bootstrap(session)

        assert flag not in result.command


def test_targeted_bootstrap_deterministic(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        assert (
            plan_targeted_bootstrap(session)
            == plan_targeted_bootstrap(session)
        )


def test_targeted_bootstrap_expired_session(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        pass

    with pytest.raises(BootstrapTargetError):
        plan_targeted_bootstrap(session)


@pytest.mark.parametrize(
    "value",
    [None, {}, [], "invalid", 123],
)
def test_targeted_bootstrap_invalid_session(value):
    with pytest.raises(BootstrapTargetError):
        plan_targeted_bootstrap(value)


def test_targeted_bootstrap_no_execution(
    bootstrap_session_fixture, monkeypatch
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

    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        plan_targeted_bootstrap(session)


def test_targeted_bootstrap_no_new_files(
    bootstrap_session_fixture,
):
    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        root = session.environment.environment_root

        before = sorted(
            str(path)
            for path in root.rglob("*")
        )

        plan_targeted_bootstrap(session)

        after = sorted(
            str(path)
            for path in root.rglob("*")
        )

        assert before == after


def test_targeted_bootstrap_runtime_preserved(
    bootstrap_session_fixture, tmp_path
):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    marker = runtime / "settings.json"
    marker.write_bytes(b"preserve")

    with bootstrap_session(
        bootstrap_session_fixture
    ) as session:
        plan_targeted_bootstrap(session)

    assert marker.read_bytes() == b"preserve"
