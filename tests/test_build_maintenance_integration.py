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

from dataclasses import replace

from io import BytesIO, StringIO

from pathlib import Path

import base64

import csv

import hashlib

import sys

import zipfile

import pytest

from installer import wheel_inventory as module

from installer.bootstrap_target import (
    validate_bootstrap_targets,
)

from installer.wheel_storage import (
    VerifiedWheel,
    parse_wheel_filename,
)

from installer.wheel_inventory import (
    WheelInventoryError,
    inspect_verified_inventory,
    verify_installation_inventory,
)

def create_inventory_wheel(
    root,
    name="example",
    *,
    members=None,
    purelib=True,
    invalid_record=False,
    directory_entries=(),
):
    version = "1.0"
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
            f"Root-Is-Purelib: {str(purelib).lower()}\n"
            "Tag: py3-none-any\n\n"
        ).encode("ascii"),
    }

    if members is None:
        members = {
            name + "/__init__.py": (
                b"raise RuntimeError('must not execute')\n"
            ),
        }

    files.update(members)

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
        for directory in directory_entries:
            archive.writestr(directory, b"")

        for filename, content in files.items():
            archive.writestr(filename, content)

    raw = buffer.getvalue()

    path = root / f"{name}-{version}-py3-none-any.whl"

    path.write_bytes(raw)
    path.chmod(0o600)

    wheel = VerifiedWheel(
        filename=path.name,
        identity=parse_wheel_filename(path.name),
        size=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
    )

    return path, wheel

from dataclasses import replace

from contextlib import contextmanager

import pytest

from installer.installation_preflight import (
    InstallationPreflightError,
    verify_installation_preflight,
)

from installer.bootstrap_session import (
    prepare_bootstrap_session,
)

from installer.installation_session import (
    prepare_installation_session,
)

from dataclasses import replace

from pathlib import Path

import pytest

from installer import transaction_integration as module

from installer.transaction_integration import (
    TransactionIntegrationError,
    prepare_verified_transaction,
)

from installer.installation_transaction import (
    inspect_transaction,
    preparation_transaction,
    InstallationTransactionError,
)

from installer.transaction_recovery import (
    diagnose_transaction,
)

@pytest.fixture
def transaction_arguments(installation, tmp_path):
    program, wheels, control, lock = installation

    bootstrap_source = tmp_path / "bootstrap-source"
    bootstrap_source.mkdir(mode=0o700)

    bootstrap_control = tmp_path / "bootstrap-control"
    bootstrap_control.mkdir(mode=0o700)

    transaction_control = tmp_path / "transaction-control"
    transaction_control.mkdir(mode=0o700)

    create_inventory_wheel(
        bootstrap_source,
        "pip",
        members={
            "pip/__init__.py": b"# fixture\n",
            "pip-1.0.dist-info/entry_points.txt": (
                b"[console_scripts]\n"
                b"pip = pip:main\n"
            ),
        },
    )

    return {
        "program_root": program,
        "bootstrap_source": bootstrap_source,
        "dependency_source": wheels,
        "transaction_control": transaction_control,
        "bootstrap_control": bootstrap_control,
        "dependency_control": control,
        "lock_document": lock,
        "system_owned": False,
    }

from pathlib import Path

import pytest

from installer.maintenance_integration import (
    MaintenanceIntegrationError,
    RUNTIME_STATE_NAME,
    prepare_maintenance_installation,
    verify_maintenance_runtime,
)

from installer.maintenance_lock import (
    runtime_instance_lock,
)

from installer.installation_transaction import (
    inspect_transaction,
)

from installer.transaction_recovery import (
    diagnose_transaction,
)


@pytest.fixture
def maintenance_arguments(transaction_arguments, tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)

    return {
        **transaction_arguments,
        "runtime_root": runtime,
    }


def write_state(root, raw):
    path = root / RUNTIME_STATE_NAME
    path.write_bytes(raw)
    path.chmod(0o600)
    return path


@pytest.mark.parametrize(
    "operation",
    ["install", "update"],
)
def test_verified_maintenance(
    maintenance_arguments, operation
):
    arguments = maintenance_arguments

    with prepare_maintenance_installation(
        **arguments,
        operation=operation,
    ) as result:

        assert result.runtime_lock_acquired is True
        assert result.runtime_state_verified is True
        assert result.preparation.preflight_bound is True

        assert (
            result.preparation.transaction.state
            == "preflight_verified"
        )

        assert diagnose_transaction(
            arguments["transaction_control"]
        ).status == "busy"

    assert inspect_transaction(
        arguments["transaction_control"]
    ).state == "preparation_complete"


def test_authorization_disabled(maintenance_arguments):
    with prepare_maintenance_installation(
        **maintenance_arguments
    ) as result:

        assert result.preparation_only is True
        assert result.installation_authorized is False
        assert result.backup_authorized is False
        assert result.restore_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False


def test_running_application_blocks_preparation(
    maintenance_arguments
):
    arguments = maintenance_arguments

    with runtime_instance_lock(
        arguments["runtime_root"]
    ):
        with pytest.raises(MaintenanceIntegrationError):
            with prepare_maintenance_installation(
                **arguments
            ):
                pytest.fail("Running application bypassed.")

    assert inspect_transaction(
        arguments["transaction_control"]
    ) is None


def test_preparation_blocks_runtime(
    maintenance_arguments
):
    arguments = maintenance_arguments

    with prepare_maintenance_installation(
        **arguments
    ):
        with pytest.raises(Exception):
            with runtime_instance_lock(
                arguments["runtime_root"]
            ):
                pytest.fail("Runtime admitted.")


def test_parallel_preparation_rejected(
    maintenance_arguments
):
    with prepare_maintenance_installation(
        **maintenance_arguments
    ):
        with pytest.raises(MaintenanceIntegrationError):
            with prepare_maintenance_installation(
                **maintenance_arguments
            ):
                pytest.fail("Parallel preparation admitted.")


def test_runtime_released_after_completion(
    maintenance_arguments
):
    with prepare_maintenance_installation(
        **maintenance_arguments
    ):
        pass

    with runtime_instance_lock(
        maintenance_arguments["runtime_root"]
    ):
        pass


@pytest.mark.parametrize(
    "error",
    [RuntimeError, KeyboardInterrupt],
)
def test_exception_releases_runtime(
    maintenance_arguments, error
):
    arguments = maintenance_arguments

    with pytest.raises(error):
        with prepare_maintenance_installation(
            **arguments
        ):
            raise error("fixture")

    with runtime_instance_lock(
        arguments["runtime_root"]
    ):
        pass

    assert inspect_transaction(
        arguments["transaction_control"]
    ).state == "aborted"


@pytest.mark.parametrize(
    "raw",
    [b"clean-v1", b"clean-v1\n"],
)
def test_clean_runtime_admitted(
    maintenance_arguments, raw
):
    root = maintenance_arguments["runtime_root"]
    path = write_state(root, raw)

    with prepare_maintenance_installation(
        **maintenance_arguments
    ):
        pass

    assert path.read_bytes() == raw


@pytest.mark.parametrize(
    "raw",
    [
        b"active-v1",
        b"active-v1\n",
        b"unknown",
        b"",
        b"clean-v2\n",
        b"x" * 129,
    ],
)
def test_unsafe_runtime_state_blocks_preparation(
    maintenance_arguments, raw
):
    arguments = maintenance_arguments

    path = write_state(
        arguments["runtime_root"],
        raw,
    )

    with pytest.raises(MaintenanceIntegrationError):
        with prepare_maintenance_installation(
            **arguments
        ):
            pytest.fail("Unsafe runtime admitted.")

    assert path.read_bytes() == raw

    assert inspect_transaction(
        arguments["transaction_control"]
    ) is None


def test_missing_state_not_created(
    maintenance_arguments
):
    root = maintenance_arguments["runtime_root"]

    with prepare_maintenance_installation(
        **maintenance_arguments
    ):
        pass

    assert not (root / RUNTIME_STATE_NAME).exists()


def test_state_symlink_rejected(
    maintenance_arguments, tmp_path
):
    root = maintenance_arguments["runtime_root"]

    external = tmp_path / "external-state"
    external.write_bytes(b"clean-v1\n")

    (root / RUNTIME_STATE_NAME).symlink_to(external)

    with pytest.raises(MaintenanceIntegrationError):
        with prepare_maintenance_installation(
            **maintenance_arguments
        ):
            pytest.fail("Symlink state admitted.")

    assert external.read_bytes() == b"clean-v1\n"


def test_state_hardlink_rejected(
    maintenance_arguments
):
    root = maintenance_arguments["runtime_root"]

    path = write_state(root, b"clean-v1\n")
    (root / "alias").hardlink_to(path)

    with pytest.raises(MaintenanceIntegrationError):
        verify_maintenance_runtime(root)


@pytest.mark.parametrize(
    "mode",
    [0o644, 0o666, 0o777],
)
def test_unsafe_state_permissions(
    maintenance_arguments, mode
):
    root = maintenance_arguments["runtime_root"]

    path = write_state(root, b"clean-v1\n")
    path.chmod(mode)

    with pytest.raises(MaintenanceIntegrationError):
        verify_maintenance_runtime(root)


def test_runtime_state_change_aborts(
    maintenance_arguments
):
    arguments = maintenance_arguments

    with pytest.raises(MaintenanceIntegrationError):
        with prepare_maintenance_installation(
            **arguments
        ):
            write_state(
                arguments["runtime_root"],
                b"active-v1\n",
            )

    assert inspect_transaction(
        arguments["transaction_control"]
    ).state == "aborted"


@pytest.mark.parametrize(
    "field",
    [
        "program_root",
        "bootstrap_source",
        "dependency_source",
        "transaction_control",
        "bootstrap_control",
        "dependency_control",
    ],
)
def test_runtime_overlap_rejected(
    maintenance_arguments, field
):
    arguments = dict(maintenance_arguments)
    arguments[field] = arguments["runtime_root"]

    with pytest.raises(MaintenanceIntegrationError):
        with prepare_maintenance_installation(
            **arguments
        ):
            pytest.fail("Overlapping runtime admitted.")


def test_runtime_data_preserved(
    maintenance_arguments
):
    root = maintenance_arguments["runtime_root"]

    directories = (
        "sources",
        "toolchains",
        "profiles",
        "patches",
        "backups",
        "logs",
        "artifacts",
        "source-config",
    )

    for name in directories:
        directory = root / name
        directory.mkdir()

        (directory / "fixture").write_bytes(
            name.encode("ascii")
        )

    with prepare_maintenance_installation(
        **maintenance_arguments
    ):
        pass

    for name in directories:
        assert (
            root / name / "fixture"
        ).read_bytes() == name.encode("ascii")


def test_no_execution_or_network(
    maintenance_arguments, monkeypatch
):
    import subprocess
    import socket
    import os

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    with prepare_maintenance_installation(
        **maintenance_arguments
    ):
        pass
