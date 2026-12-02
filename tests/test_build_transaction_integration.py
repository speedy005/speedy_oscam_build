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


@pytest.mark.parametrize(
    "operation",
    ["install", "update"],
)
def test_verified_transaction(
    transaction_arguments, operation
):
    arguments = transaction_arguments
    control = arguments["transaction_control"]

    with prepare_verified_transaction(
        **arguments,
        operation=operation,
    ) as result:
        assert result.preflight_bound is True
        assert result.transaction.operation == operation
        assert result.transaction.state == "preflight_verified"

        assert inspect_transaction(control) == result.transaction

        assert result.bootstrap_session_root.is_dir()
        assert result.dependency_session_root.is_dir()

        assert result.preparation_only is True
        assert result.installation_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False

    assert not result.bootstrap_session_root.exists()
    assert not result.dependency_session_root.exists()

    assert (
        inspect_transaction(control).state
        == "preparation_complete"
    )


def test_live_transaction_busy(transaction_arguments):
    arguments = transaction_arguments

    with prepare_verified_transaction(**arguments):
        status = diagnose_transaction(
            arguments["transaction_control"]
        )

        assert status.status == "busy"
        assert status.lock_busy is True
        assert status.new_transaction_possible is False


def test_parallel_operation_rejected(
    transaction_arguments
):
    arguments = transaction_arguments

    with prepare_verified_transaction(**arguments):
        with pytest.raises(InstallationTransactionError):
            with preparation_transaction(
                arguments["transaction_control"],
                "backup",
            ):
                pytest.fail("Parallel operation admitted.")


def test_failed_preflight_aborts(
    transaction_arguments, monkeypatch
):
    arguments = transaction_arguments

    def fail(*args, **kwargs):
        raise RuntimeError("fixture preflight failure")

    monkeypatch.setattr(
        module,
        "verify_installation_preflight",
        fail,
    )

    with pytest.raises(RuntimeError):
        with prepare_verified_transaction(**arguments):
            pytest.fail("Failed preflight admitted.")

    assert inspect_transaction(
        arguments["transaction_control"]
    ).state == "aborted"


def test_consumer_exception_aborts(
    transaction_arguments
):
    arguments = transaction_arguments

    with pytest.raises(RuntimeError):
        with prepare_verified_transaction(
            **arguments
        ) as result:
            raise RuntimeError("fixture")

    assert inspect_transaction(
        arguments["transaction_control"]
    ).state == "aborted"

    assert not result.bootstrap_session_root.exists()
    assert not result.dependency_session_root.exists()


def test_final_preflight_revalidated(
    transaction_arguments, monkeypatch
):
    original = module.verify_installation_preflight
    calls = []

    def tracked(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(
        module,
        "verify_installation_preflight",
        tracked,
    )

    with prepare_verified_transaction(
        **transaction_arguments
    ):
        assert len(calls) == 1

    assert len(calls) == 2


def test_changed_snapshot_aborts(
    transaction_arguments
):
    arguments = transaction_arguments

    with pytest.raises(ValueError):
        with prepare_verified_transaction(
            **arguments
        ) as result:
            wheel = next(
                (
                    result.bootstrap_session_root
                    / "wheelhouse"
                ).iterdir()
            )

            wheel.write_bytes(b"modified")

    assert inspect_transaction(
        arguments["transaction_control"]
    ).state == "aborted"


@pytest.mark.parametrize(
    "field,value",
    [
        ("shared_environment_verified", False),
        ("dependency_snapshot_verified", False),
        ("combined_destinations_verified", False),
        ("combined_entry_points_verified", False),
        ("bootstrap_authorized", True),
        ("installation_authorized", True),
        ("network_authorized", True),
        ("execution_performed", True),
    ],
)
def test_incomplete_preflight_rejected(
    transaction_arguments, monkeypatch, field, value
):
    original = module.verify_installation_preflight

    def modified(*args, **kwargs):
        return replace(
            original(*args, **kwargs),
            **{field: value},
        )

    monkeypatch.setattr(
        module,
        "verify_installation_preflight",
        modified,
    )

    with pytest.raises(TransactionIntegrationError):
        with prepare_verified_transaction(
            **transaction_arguments
        ):
            pytest.fail("Invalid preflight admitted.")


@pytest.mark.parametrize(
    "field",
    [
        "bootstrap_control",
        "dependency_control",
        "bootstrap_source",
        "dependency_source",
        "program_root",
    ],
)
def test_overlapping_paths_rejected(
    transaction_arguments, field
):
    arguments = dict(transaction_arguments)

    arguments[field] = arguments[
        "transaction_control"
    ]

    with pytest.raises(TransactionIntegrationError):
        with prepare_verified_transaction(**arguments):
            pytest.fail("Overlapping paths admitted.")


@pytest.mark.parametrize(
    "operation",
    ["backup", "restore", None, [], "invalid"],
)
def test_unsupported_operation(
    transaction_arguments, operation
):
    with pytest.raises(TransactionIntegrationError):
        with prepare_verified_transaction(
            **transaction_arguments,
            operation=operation,
        ):
            pytest.fail("Invalid operation admitted.")


def test_relative_path_rejected(
    transaction_arguments
):
    arguments = dict(transaction_arguments)
    arguments["program_root"] = Path("relative")

    with pytest.raises(TransactionIntegrationError):
        with prepare_verified_transaction(**arguments):
            pytest.fail("Relative path admitted.")


def test_runtime_files_unchanged(
    transaction_arguments, tmp_path
):
    runtime = tmp_path / "runtime"
    runtime.mkdir()

    marker = runtime / "settings.json"
    marker.write_bytes(b"preserve")

    with prepare_verified_transaction(
        **transaction_arguments
    ):
        pass

    assert marker.read_bytes() == b"preserve"


def test_no_execution_or_network(
    transaction_arguments, monkeypatch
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

    with prepare_verified_transaction(
        **transaction_arguments
    ):
        pass


@pytest.mark.parametrize("simulate", [False, True])
def test_offline_transaction_simulation_enabled(
    monkeypatch, simulate
):
    import inspect
    import installer.transaction_integration as integration

    signature = inspect.signature(
        integration.prepare_verified_transaction
    )

    assert signature.parameters["simulate_offline"].default is False

    calls = []

    def simulate_preparation(preparation):
        calls.append(preparation)
        return preparation

    monkeypatch.setattr(
        integration,
        "_simulate_preparation",
        simulate_preparation,
    )

    from pathlib import Path
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(
        prefix="speedy-offline-invalid-"
    ) as temporary:
        root = Path(temporary).resolve()

        with pytest.raises(
            integration.TransactionIntegrationError
        ):
            with integration.prepare_verified_transaction(
                root,
                root,
                root,
                root,
                root,
                root,
                b"invalid",
                simulate_offline=simulate,
            ):
                pytest.fail("Overlapping paths accepted.")

    assert calls == []




@pytest.fixture
def protected_controller_runtime(tmp_path):
    from app.core.instance_lock import runtime_instance_lock

    runtime = tmp_path / "protected-controller-runtime"
    runtime.mkdir(mode=0o700)

    with runtime_instance_lock(runtime, create=True):
        pass

    return runtime


@pytest.fixture
def protected_controller_observations(monkeypatch):
    import installer.execution_integration as execution

    original_capture = execution._capture_reserved_execution_binding
    original_verify = execution._verify_reserved_execution_binding

    observations = {
        "captures": [],
        "verifications": [],
        "internal_verifications": [],
        "capture_active": False,
    }

    def capture(*args, **kwargs):
        assert observations["capture_active"] is False
        assert not observations["captures"]

        observations["capture_active"] = True

        try:
            result = original_capture(*args, **kwargs)
        finally:
            observations["capture_active"] = False

        assert len(observations["internal_verifications"]) == 1
        assert observations["internal_verifications"][0] is result

        observations["captures"].append(
            (args, result)
        )

        print("PASSED: Internal capture verification completed.")

        return result

    def verify(*args, **kwargs):
        if observations["capture_active"] is True:
            assert not observations["captures"]

            result = original_verify(*args, **kwargs)

            assert result is args[4]

            observations["internal_verifications"].append(
                result
            )

            return result

        assert len(observations["captures"]) == 1

        original_arguments, binding = observations["captures"][0]

        assert len(args) == 5

        for actual, expected in zip(
            args[:4],
            original_arguments,
        ):
            assert actual is expected

        assert args[4] is binding

        result = original_verify(*args, **kwargs)

        assert result is binding

        observations["verifications"].append(result)

        return result

    monkeypatch.setattr(
        execution,
        "_capture_reserved_execution_binding",
        capture,
    )

    monkeypatch.setattr(
        execution,
        "_verify_reserved_execution_binding",
        verify,
    )

    return observations


def test_protected_controller_real_sessions(
    transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
    monkeypatch,
):
    from app.core.instance_lock import runtime_instance_lock

    runtime = protected_controller_runtime
    observations = protected_controller_observations

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = runtime

    control = arguments["transaction_control"]

    original_transaction = module.preparation_transaction

    from contextlib import contextmanager

    completion_checks = []

    @contextmanager
    def observe_transaction(*args, **kwargs):
        with original_transaction(*args, **kwargs) as transaction:
            original_transition = transaction.transition

            def transition(state):
                if state == "preparation_complete":
                    assert not result.bootstrap_session_root.exists()
                    assert not result.dependency_session_root.exists()

                    completion_checks.append(True)

                    print(
                        "PASSED: Both private sessions removed "
                        "before persistent completion."
                    )

                return original_transition(state)

            monkeypatch.setattr(
                transaction,
                "transition",
                transition,
            )

            yield transaction

    monkeypatch.setattr(
        module,
        "preparation_transaction",
        observe_transaction,
    )

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as result:

        assert result.preflight_bound is True
        assert result.preparation_only is True
        assert result.installation_authorized is False
        assert result.network_authorized is False
        assert result.execution_performed is False

        state = inspect_transaction(control)

        assert state == result.transaction
        assert state.state == "preflight_verified"
        assert state.operation == "install"

        print("PASSED: Actual persistent transaction bound.")

        assert result.bootstrap_session_root.is_dir()
        assert result.dependency_session_root.is_dir()

        assert len(observations["captures"]) == 1

        captured, binding = observations["captures"][0]

        bootstrap, dependencies, bound_runtime, reservation = captured

        assert bootstrap is result.bootstrap_session
        assert dependencies is result.dependency_session
        assert bound_runtime == runtime

        reservation.verify(runtime)

        print("PASSED: Actual runtime reservation verified.")
        print("PASSED: Original private sessions bound.")

        assert len(observations["verifications"]) >= 1

        with pytest.raises(InstallationTransactionError):
            with preparation_transaction(control, "backup"):
                pytest.fail("Parallel transaction admitted.")

        print("PASSED: Parallel transaction rejected.")

        assert inspect_transaction(control) == state

    completed = inspect_transaction(control)

    assert completed.state == "preparation_complete"
    assert completed.transaction_id == state.transaction_id
    assert completed.installation_authorized is False
    assert completed.execution_performed is False

    assert completion_checks == [True]

    assert len(observations["captures"]) == 1
    assert len(observations["verifications"]) >= 3

    assert not result.bootstrap_session_root.exists()
    assert not result.dependency_session_root.exists()

    print("PASSED: Original binding reused without recapture.")
    print("PASSED: Persistent preparation completed.")

    with runtime_instance_lock(runtime, create=False):
        pass

    print("PASSED: Runtime reservation released.")


def test_protected_controller_cleanup_failure(
    transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
    monkeypatch,
):
    from contextlib import contextmanager
    from app.core.instance_lock import runtime_instance_lock

    runtime = protected_controller_runtime
    observations = protected_controller_observations

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = runtime

    control = arguments["transaction_control"]

    original_session = module.prepare_installation_session

    @contextmanager
    def failing_cleanup(*args, **kwargs):
        with original_session(*args, **kwargs) as session:
            yield session

        raise RuntimeError(
            "Injected private session cleanup failure."
        )

    monkeypatch.setattr(
        module,
        "prepare_installation_session",
        failing_cleanup,
    )

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    with pytest.raises(
        (RuntimeError, SharedRuntimeReservationError),
    ) as failure:
        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as result:

            state = inspect_transaction(control)

            assert state.state == "preflight_verified"
            assert len(observations["captures"]) == 1

            assert result.bootstrap_session_root.is_dir()
            assert result.dependency_session_root.is_dir()

    cause = failure.value
    causes = []

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        type(item) is RuntimeError
        and str(item) == "Injected private session cleanup failure."
        for item in causes
    ), causes

    print("PASSED: Original cleanup exception verified.")

    aborted = inspect_transaction(control)

    assert aborted.state == "aborted"
    assert aborted.transaction_id == state.transaction_id
    assert aborted.installation_authorized is False
    assert aborted.execution_performed is False

    assert len(observations["captures"]) == 1
    assert len(observations["verifications"]) >= 3

    assert not result.bootstrap_session_root.exists()
    assert not result.dependency_session_root.exists()

    print("PASSED: Cleanup exception prevents completion.")
    print("PASSED: Original transaction persisted as aborted.")
    print("PASSED: Both private sessions cleaned up.")

    with runtime_instance_lock(runtime, create=False):
        pass

    print("PASSED: Runtime reservation released after failure.")


def test_protected_controller_snapshot_change(
    transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
):
    from app.core.instance_lock import runtime_instance_lock

    runtime = protected_controller_runtime
    observations = protected_controller_observations

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = runtime

    control = arguments["transaction_control"]

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    from installer.execution_integration import (
        ExecutionIntegrationError,
    )

    with pytest.raises(
        (ValueError, SharedRuntimeReservationError),
    ) as failure:
        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as result:

            state = inspect_transaction(control)

            assert state.state == "preflight_verified"

            wheel = next(
                (
                    result.bootstrap_session_root
                    / "wheelhouse"
                ).iterdir()
            )

            wheel.write_bytes(b"modified")

    cause = failure.value
    causes = []

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        isinstance(item, ExecutionIntegrationError)
        or (
            isinstance(item, ValueError)
            and not isinstance(item, SharedRuntimeReservationError)
        )
        for item in causes
    ), causes

    assert not any(
        isinstance(item, AssertionError)
        for item in causes
    ), causes

    print("PASSED: Underlying snapshot verification failure confirmed.")

    aborted = inspect_transaction(control)

    assert aborted.state == "aborted"
    assert aborted.transaction_id == state.transaction_id
    assert aborted.execution_performed is False
    assert aborted.installation_authorized is False

    assert len(observations["captures"]) == 1

    assert not result.bootstrap_session_root.exists()
    assert not result.dependency_session_root.exists()

    print("PASSED: Modified private wheel rejected.")
    print("PASSED: No replacement binding captured.")
    print("PASSED: Modified snapshot transaction aborted.")

    with runtime_instance_lock(runtime, create=False):
        pass

    print("PASSED: Runtime reservation released after tampering.")




def test_live_preparation_verifier(
    transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
):
    from dataclasses import replace
    import threading

    from installer.transaction_integration import (
        verify_live_preparation,
        TransactionIntegrationError,
        _LIVE_PREPARATIONS,
    )

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    observations = protected_controller_observations

    assert not _LIVE_PREPARATIONS

    with pytest.raises(TransactionIntegrationError):
        verify_live_preparation(None)

    print("PASSED: Missing preparation rejected.")

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        assert len(_LIVE_PREPARATIONS) == 1

        for _ in range(10):
            assert (
                verify_live_preparation(preparation)
                is preparation
            )

        assert len(observations["captures"]) == 1

        print("PASSED: Ten live checks without recapture.")

        reconstructed = replace(preparation)

        assert reconstructed == preparation
        assert reconstructed is not preparation

        with pytest.raises(TransactionIntegrationError):
            verify_live_preparation(reconstructed)

        print("PASSED: Reconstructed preparation rejected.")

        errors = []

        def foreign_thread():
            try:
                verify_live_preparation(preparation)
            except TransactionIntegrationError as exc:
                errors.append(exc)

        worker = threading.Thread(target=foreign_thread)
        worker.start()
        worker.join(timeout=10)

        assert not worker.is_alive()
        assert len(errors) == 1

        print("PASSED: Foreign thread rejected.")

        assert preparation.execution_performed is False
        assert preparation.installation_authorized is False

    assert not _LIVE_PREPARATIONS

    with pytest.raises(TransactionIntegrationError):
        verify_live_preparation(preparation)

    print("PASSED: Expired preparation rejected.")
    print("PASSED: Registration removed after completion.")


def test_live_preparation_unprotected_rejected(
    transaction_arguments,
):
    from installer.transaction_integration import (
        verify_live_preparation,
        TransactionIntegrationError,
        _LIVE_PREPARATIONS,
    )

    with prepare_verified_transaction(
        **transaction_arguments,
        operation="install",
    ) as preparation:

        with pytest.raises(TransactionIntegrationError):
            verify_live_preparation(preparation)

        assert not _LIVE_PREPARATIONS

    print("PASSED: Unprotected preparation rejected.")


def test_live_preparation_exception_cleanup(
    transaction_arguments,
    protected_controller_runtime,
):
    from installer.transaction_integration import (
        verify_live_preparation,
        TransactionIntegrationError,
        _LIVE_PREPARATIONS,
    )

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    control = arguments["transaction_control"]

    with pytest.raises(
        (RuntimeError, SharedRuntimeReservationError)
    ) as failure:

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            assert (
                verify_live_preparation(preparation)
                is preparation
            )

            raise RuntimeError(
                "Injected live preparation failure."
            )

    cause = failure.value
    causes = []

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        type(item) is RuntimeError
        and str(item) == "Injected live preparation failure."
        for item in causes
    )

    assert not _LIVE_PREPARATIONS

    with pytest.raises(TransactionIntegrationError):
        verify_live_preparation(preparation)

    state = inspect_transaction(control)

    assert state.state == "aborted"
    assert state.execution_performed is False
    assert state.installation_authorized is False

    print("PASSED: Registration removed after exception.")
    print("PASSED: Failed preparation persisted as aborted.")




def test_execution_live_binding_identity(
    transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
):
    from dataclasses import replace

    from installer.execution_integration import (
        ExecutionIntegrationError,
        _require_live_execution_preparation,
    )

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        preflight = preparation.preflight
        bootstrap = preparation.bootstrap_session
        dependencies = preparation.dependency_session

        for _ in range(10):
            assert _require_live_execution_preparation(
                preparation,
                preflight,
                bootstrap,
                dependencies,
            ) is preparation

        print("PASSED: Ten original execution bindings verified.")

        invalid = (
            (None, preflight, bootstrap, dependencies),
            (
                replace(preparation),
                preflight,
                bootstrap,
                dependencies,
            ),
            (
                preparation,
                replace(preflight),
                bootstrap,
                dependencies,
            ),
            (
                preparation,
                preflight,
                replace(bootstrap),
                dependencies,
            ),
            (
                preparation,
                preflight,
                bootstrap,
                replace(dependencies),
            ),
        )

        for evidence in invalid:
            with pytest.raises(ExecutionIntegrationError):
                _require_live_execution_preparation(*evidence)

        print("PASSED: Five missing or substituted bindings rejected.")

        assert len(
            protected_controller_observations["captures"]
        ) == 1

        print("PASSED: Original evidence never recaptured.")

    with pytest.raises(ExecutionIntegrationError):
        _require_live_execution_preparation(
            preparation,
            preflight,
            bootstrap,
            dependencies,
        )

    print("PASSED: Expired execution binding rejected.")


def test_execution_live_binding_remains_unauthorized(
    bundled_local_transaction_arguments,
    protected_controller_runtime,
    monkeypatch,
):
    import installer.execution_integration as execution

    arguments = dict(bundled_local_transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    calls = []

    def forbidden(*args, **kwargs):
        calls.append(args)
        pytest.fail("Installation process must remain blocked.")

    monkeypatch.setattr(
        execution,
        "run_installer_process",
        forbidden,
    )

    import subprocess
    import installer.supervised_execution_adapter as adapter
    import installer.process_supervisor_execution as supervisor

    diagnostic_calls = []

    class DiagnosticDenied(execution.ExecutionIntegrationError):
        pass

    def denied_diagnostic(candidate, **kwargs):
        assert candidate is preparation
        assert kwargs["phase"] == "runtime_scheme_probe"
        assert kwargs["expected_backend_sha256"] == (
            "523da3e7399044be5163aee6f57a77a6"
            "bef7454376e28f0a0627920bae1b76b6"
        )
        diagnostic_calls.append(candidate)
        raise DiagnosticDenied("Intentional runtime diagnostic denial.")

    monkeypatch.setattr(
        supervisor,
        "run_supervised_installer_process",
        denied_diagnostic,
    )

    monkeypatch.setattr(
        adapter,
        "execute_supervised_phase",
        forbidden,
    )

    monkeypatch.setattr(
        subprocess,
        "Popen",
        forbidden,
    )

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )
    from installer.execution_integration import (
        ExecutionIntegrationError,
    )

    with pytest.raises(
        (ExecutionIntegrationError, SharedRuntimeReservationError),
    ) as completion_failure:
        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            def execute(**kwargs):
                return execution.execute_verified_installation(
                    preparation.preflight,
                    preparation.bootstrap_session,
                    preparation.dependency_session,
                    (),
                    confirmed=True,
                    local_backend_sha256='523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6',
                    **kwargs,
                )

            with pytest.raises(
                execution.ExecutionIntegrationError,
                match="Live execution preparation unavailable",
            ):
                execute()

            print("PASSED: Missing live preparation blocks execution.")

            # The real authorization provider must still reject.
            # Do not mock it to grant authorization.

            with pytest.raises(Exception) as direct:
                execution.require_execution_authorization(
                    preparation.preflight
                )

            assert not isinstance(direct.value, AssertionError)

            with pytest.raises(DiagnosticDenied) as blocked:
                execute(live_preparation=preparation)

            assert str(blocked.value) == (
                "Intentional runtime diagnostic denial."
            )
            assert diagnostic_calls == [preparation]
            assert not execution._LIVE_EXECUTION_RESULTS
            print("PASSED: Local diagnostic denial preserved.")

            assert not calls

            print("PASSED: Original authorization rejection preserved.")
            print("PASSED: No installation process invoked.")


    cause = completion_failure.value
    causes = []

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        isinstance(item, ExecutionIntegrationError)
        and str(item) == (
            "Incomplete execution attempt prevents completion."
        )
        for item in causes
    ), causes

    assert inspect_transaction(
        arguments["transaction_control"]
    ).state == "aborted"

    print("PASSED: Caught authorization denial forces abort.")

    assert not calls




@pytest.mark.parametrize("stop_at", (1, 2, 6, 11, 16, 21, 24, 33, 36, 45, 48, 63, 64))
def test_execution_thirteen_live_checkpoints(bundled_local_transaction_arguments, tmp_path, monkeypatch, stop_at):
    import hashlib
    from installer import execution_integration as execution
    from installer import transaction_integration as integration
    from installer.wheel_storage import VerifiedWheel, parse_wheel_filename
    import installer.execution_integration as execution
    import installer.transaction_integration as transaction
    from installer.shared_runtime_reservation import SharedRuntimeReservationError
    from app.core.instance_lock import runtime_instance_lock
    arguments = dict(bundled_local_transaction_arguments)
    control = arguments['transaction_control']
    runtime = arguments['runtime_root']
    for key in ('program_root', 'runtime_root', 'transaction_control'):
        assert Path(arguments[key]).resolve().is_relative_to(tmp_path.resolve())
    original_live = execution._require_live_execution_preparation
    checks = []

    import installer.supervised_execution_adapter as adapter

    original_phase = adapter.execute_supervised_phase
    original_postcheck = execution.verify_installation_postcheck
    original_validation = execution._validate_execution_postcheck_binding

    events = []
    phases = []
    completed = []
    postchecks = []
    validations = []

    expected_phases = (
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    )

    def observe_phase(candidate, *args, **kwargs):
        assert candidate is preparation
        phase = kwargs["phase"]
        assert phase == expected_phases[len(phases)]
        phases.append(phase)
        events.append(("phase_begin", phase))
        assert kwargs["local_confirmed"] is True
        assert kwargs["local_runtime_result"] is not None
        assert kwargs["expected_backend_sha256"] == (
            "523da3e7399044be5163aee6f57a77a6b"
            "ef7454376e28f0a0627920bae1b76b6"
        )

        result = original_phase(candidate, *args, **kwargs)

        completed.append(phase)
        events.append(("phase_end", phase))
        assert result.returncode == 0
        print("REAL PHASE COMPLETED:", phase)
        return result

    def observe_postcheck(candidate, wheels):
        assert candidate == preparation.preflight
        assert tuple(completed) == expected_phases
        assert len(wheels) == 16
        result = original_postcheck(candidate, wheels)
        postchecks.append(result)
        events.append(("postcheck", len(postchecks)))
        assert result.complete_inventory_verified is True
        assert result.generated_scripts_verified is True
        print("REAL POSTCHECK COMPLETED")
        return result

    def observe_validation(result, candidate, root):
        assert candidate == preparation.preflight
        assert root == candidate.program_root
        assert result.postcheck.program_root == root
        assert tuple(completed) == expected_phases
        assert len(postchecks) == 1
        assert result.completed_phases == (
            *expected_phases,
            "installation_postcheck",
        )

        if validations:
            assert validations[0] is result

        value = original_validation(result, candidate, root)
        validations.append(result)
        events.append(("validation", len(validations)))
        assert result.production_authorized is False
        assert result.startup_authorized is False
        assert result.installation_complete is False
        print("REAL RESULT VALIDATION:", len(validations))
        return value

    monkeypatch.setattr(
        adapter, "execute_supervised_phase", observe_phase
    )
    monkeypatch.setattr(
        execution, "verify_installation_postcheck",
        observe_postcheck
    )
    monkeypatch.setattr(
        execution, "_validate_execution_postcheck_binding",
        observe_validation
    )

    class CheckpointStop(RuntimeError):
        pass

    def observe_live(*args, **kwargs):
        actual = original_live(*args, **kwargs)
        assert actual is preparation
        checks.append(actual)
        number = len(checks)
        events.append(("live", number))
        persistent = inspect_transaction(control)
        expected_state = 'preflight_verified' if number <= 16 else 'execution_started' if number <= 63 else 'execution_verified'
        expected_revision = 1 if number <= 16 else 2 if number <= 63 else 3
        assert persistent.state == expected_state
        assert persistent.revision == expected_revision
        registered = execution._LIVE_EXECUTION_RESULTS.get(id(preparation))
        if number <= 63:
            assert registered is None
        else:
            assert registered is not None
            assert registered[0] is preparation
        print('LIVE:', number, persistent.state, persistent.revision, 'registered:', registered is not None)
        if number == stop_at:
            raise CheckpointStop(f'Intentional local checkpoint stop: {number}')
        return actual

    def forbidden_authorization(*args, **kwargs):
        pytest.fail('Unexpected legacy production authorization.')
    monkeypatch.setattr(execution, '_require_live_execution_preparation', observe_live)
    monkeypatch.setattr(execution, 'require_execution_authorization', forbidden_authorization)
    with pytest.raises((CheckpointStop, SharedRuntimeReservationError)) as failure:
        with prepare_verified_transaction(**arguments, operation='install') as preparation:
            assert inspect_transaction(control).state == 'preflight_verified'
            preflight = preparation.preflight
            initial = inspect_transaction(control)
            assert initial.state == 'preflight_verified'
            assert initial.revision == 1
            assert integration.verify_live_preparation(preparation) is preparation
            assert preflight.bootstrap_packages == ('pip',)
            assert len(preflight.dependency_packages) == 15
            assert len(preflight.inventory.wheels) == 16
            paths = tuple(sorted(preparation.bootstrap_session.wheel_root.glob('*.whl'))) + tuple(sorted(preparation.dependency_session.wheel_root.glob('*.whl')))
            assert len(paths) == 16
            wheels = tuple(((path, VerifiedWheel(filename=path.name, identity=parse_wheel_filename(path.name), size=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())) for path in paths))
            expected = {(item.filename, item.sha256) for item in preflight.inventory.wheels}
            actual = {(wheel.filename, wheel.sha256) for path, wheel in wheels}
            assert actual == expected
            assert len(actual) == 16
            for path, wheel in wheels:
                assert path.is_file()
                assert not path.is_symlink()
                print('VERIFIED WHEEL:', wheel.filename, wheel.sha256)
            print('Originales Paketinventar: 15/15 OK')
            print('Starte echte isolierte Offline-Installation')
            execution.execute_verified_installation(preparation.preflight, preparation.bootstrap_session, preparation.dependency_session, wheels, confirmed=True, live_preparation=preparation, local_backend_sha256='523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6')
            pytest.fail('Execution continued after checkpoint.')
    causes = []
    cause = failure.value
    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__
    assert any((type(item) is CheckpointStop and str(item) == f'Intentional local checkpoint stop: {stop_at}' for item in causes)), causes
    assert len(checks) == stop_at

    expected_started = sum(
        stop_at > number for number in (21, 33, 45)
    )

    expected_completed = sum(
        stop_at >= number for number in (24, 36, 48)
    )

    assert len(phases) == expected_started
    assert len(completed) == expected_completed

    assert len(postchecks) == int(stop_at >= 63)

    assert len(validations) == (
        int(stop_at >= 63) + int(stop_at >= 64)
    )

    assert [
        event for event in events
        if event[0] == "live"
    ] == [
        ("live", number)
        for number in range(1, stop_at + 1)
    ]

    assert events[-1] == ("live", stop_at)

    for phase in completed:
        assert events.index(
            ("phase_begin", phase)
        ) < events.index(
            ("phase_end", phase)
        )

    if postchecks:
        assert events.index(
            ("phase_end", "dependency_check")
        ) < events.index(("postcheck", 1))

    if validations:
        assert events.index(
            ("postcheck", 1)
        ) < events.index(("validation", 1))

    print("Exact phase counts and event order: OK")

    assert tuple(phases) == expected_phases[:len(phases)]
    assert tuple(completed) == expected_phases[:len(completed)]
    assert len(completed) <= len(phases)
    assert len(postchecks) <= 1
    assert len(validations) <= 2

    if stop_at <= 16:
        assert not phases
        assert not completed
        assert not postchecks
        assert not validations

    if stop_at == 64:
        assert tuple(phases) == expected_phases
        assert tuple(completed) == expected_phases
        assert len(postchecks) == 1
        assert len(validations) == 2

    print("OBSERVED PHASES:", phases)
    print("COMPLETED PHASES:", completed)
    print("POSTCHECK COUNT:", len(postchecks))
    print("RESULT VALIDATION COUNT:", len(validations))
    assert all((item is preparation for item in checks))
    persistent = inspect_transaction(control)
    assert persistent.state == ('aborted' if stop_at <= 16 else 'recovery_required')
    assert persistent.revision == (2 if stop_at <= 16 else 3 if stop_at <= 63 else 4)
    assert persistent.preparation_only is True
    assert persistent.transaction_id == initial.transaction_id
    assert persistent.execution_performed is False
    assert persistent.installation_authorized is False
    assert persistent.network_authorized is False

    print("Original transaction identity preserved: OK")
    print("Persistent authorization flags remain disabled: OK")

    assert not transaction._LIVE_PREPARATIONS
    assert not transaction._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_RESULTS
    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    with pytest.raises(transaction.TransactionIntegrationError):
        transaction.verify_live_preparation(preparation)

    print("Private bootstrap session removed: OK")
    print("Private dependency session removed: OK")
    print("Expired preparation rejected: OK")

    with runtime_instance_lock(runtime, create=False):
        pass
    print('Exact checkpoint interruption: OK')
    print('Persistent recovery state: OK')
    print('Execution registries cleared: OK')
    print('Runtime reservation released: OK')




def test_unregistered_execution_result_rejected(
    transaction_arguments,
    protected_controller_runtime,
):
    import installer.execution_integration as execution

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    assert not execution._LIVE_EXECUTION_RESULTS

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        preflight = preparation.preflight

        postcheck = execution.InstallationPostcheck(
            program_root=preflight.program_root,
            environment_root=preflight.program_root / ".venv",
            dependency_lock_sha256=preflight.dependency_lock_sha256,
            packages=None,
            files=None,
        )

        result = execution.ExecutionIntegrationResult(
            program_root=preflight.program_root,
            completed_phases=(
                "offline_bootstrap",
                "offline_dependencies",
                "dependency_check",
                "installation_postcheck",
            ),
            postcheck=postcheck,
        )

        assert result.execution_performed is True

        with pytest.raises(
            execution.ExecutionIntegrationError,
            match="Original registered execution result required",
        ):
            execution.require_live_execution_result(
                preparation,
                result,
            )

        assert not execution._LIVE_EXECUTION_RESULTS

        print(
            "PASSED: Constructed execution result rejected "
            "despite execution_performed=True."
        )

    assert not execution._LIVE_EXECUTION_RESULTS


def test_execution_result_registration_lifetime(
    transaction_arguments,
    protected_controller_runtime,
    monkeypatch,
):
    from dataclasses import replace

    import installer.execution_integration as execution

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    # Test registry semantics only.
    # No installation or authorization is performed.

    validation_calls = []

    def simulated_validation(result, preflight, root):
        assert type(result) is execution.ExecutionIntegrationResult
        assert result.program_root == root
        assert preflight.program_root == root

        validation_calls.append(result)

    monkeypatch.setattr(
        execution,
        "_validate_execution_postcheck_binding",
        simulated_validation,
    )

    assert not execution._LIVE_EXECUTION_RESULTS

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        preflight = preparation.preflight

        result = execution.ExecutionIntegrationResult(
            program_root=preflight.program_root,
            completed_phases=(
                "offline_bootstrap",
                "offline_dependencies",
                "dependency_check",
                "installation_postcheck",
            ),
            postcheck=None,
        )

        execution._claim_live_execution_attempt(
            preparation,
        )

        execution._register_live_execution_result(
            preparation,
            result,
        )

        assert execution.require_live_execution_result(
            preparation,
            result,
        ) is result

        print("PASSED: Original registered result accepted.")

        reconstructed = replace(result)

        assert reconstructed == result
        assert reconstructed is not result

        with pytest.raises(execution.ExecutionIntegrationError):
            execution.require_live_execution_result(
                preparation,
                reconstructed,
            )

        print("PASSED: Reconstructed result rejected.")

        with pytest.raises(execution.ExecutionIntegrationError):
            execution.require_live_execution_result(
                replace(preparation),
                result,
            )

        print("PASSED: Reconstructed preparation rejected.")

        with pytest.raises(
            execution.ExecutionIntegrationError,
            match="Execution result already registered",
        ):
            execution._register_live_execution_result(
                preparation,
                reconstructed,
            )

        assert execution.require_live_execution_result(
            preparation,
            result,
        ) is result

        print("PASSED: Duplicate registration rejected.")

    assert not execution._LIVE_EXECUTION_RESULTS

    with pytest.raises(execution.ExecutionIntegrationError):
        execution.require_live_execution_result(
            preparation,
            result,
        )

    assert validation_calls

    print("PASSED: Result registration removed on context exit.")
    print("PASSED: Expired execution result rejected.")


def test_execution_result_registry_exception_cleanup(
    transaction_arguments,
    protected_controller_runtime,
    monkeypatch,
):
    import installer.execution_integration as execution

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    control = arguments["transaction_control"]

    monkeypatch.setattr(
        execution,
        "_validate_execution_postcheck_binding",
        lambda *args: None,
    )

    with pytest.raises(
        (RuntimeError, SharedRuntimeReservationError)
    ) as failure:

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            result = execution.ExecutionIntegrationResult(
                program_root=preparation.preflight.program_root,
                completed_phases=(),
                postcheck=None,
            )

            execution._register_live_execution_result(
                preparation,
                result,
            )

            assert len(execution._LIVE_EXECUTION_RESULTS) == 1

            raise RuntimeError(
                "Injected execution result lifetime failure."
            )

    cause = failure.value
    causes = []

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        type(item) is RuntimeError
        and str(item) == (
            "Injected execution result lifetime failure."
        )
        for item in causes
    )

    assert not execution._LIVE_EXECUTION_RESULTS

    state = inspect_transaction(control)

    assert state.state == "aborted"
    assert state.execution_performed is False
    assert state.installation_authorized is False

    print("PASSED: Result registration removed after exception.")
    print("PASSED: Failed transaction persisted as aborted.")




def test_execution_entry_point_result_registration(bundled_local_transaction_arguments, tmp_path, monkeypatch):
    """Real isolated installation of the complete bundled inventory."""
    import hashlib
    from dataclasses import replace
    from installer import execution_integration as execution
    from installer import transaction_integration as integration
    from installer.wheel_storage import VerifiedWheel, parse_wheel_filename
    from app.core.instance_lock import runtime_instance_lock
    arguments = dict(bundled_local_transaction_arguments)
    program = arguments['program_root']
    control = arguments['transaction_control']
    runtime = arguments['runtime_root']
    for key in ('program_root', 'bootstrap_source', 'dependency_source', 'transaction_control', 'bootstrap_control', 'dependency_control', 'runtime_root'):
        directory = arguments[key]
        assert directory.resolve().is_relative_to(tmp_path.resolve()), key
    assert not tuple((program / '.venv').rglob('*.dist-info'))
    backend_digest = '523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6'
    print('Temporaeres Testprogramm:', program)
    print('Temporaere Laufzeit:', runtime)
    print('Keine produktive Installation: OK')
    with prepare_verified_transaction(**arguments, operation='install') as preparation:
        preflight = preparation.preflight
        initial = inspect_transaction(control)
        assert initial.state == 'preflight_verified'
        assert initial.revision == 1
        assert integration.verify_live_preparation(preparation) is preparation
        assert preflight.bootstrap_packages == ('pip',)
        assert len(preflight.dependency_packages) == 15
        assert len(preflight.inventory.wheels) == 16
        paths = tuple(sorted(preparation.bootstrap_session.wheel_root.glob('*.whl'))) + tuple(sorted(preparation.dependency_session.wheel_root.glob('*.whl')))
        assert len(paths) == 16
        wheels = tuple(((path, VerifiedWheel(filename=path.name, identity=parse_wheel_filename(path.name), size=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())) for path in paths))
        expected = {(item.filename, item.sha256) for item in preflight.inventory.wheels}
        actual = {(wheel.filename, wheel.sha256) for path, wheel in wheels}
        assert actual == expected
        assert len(actual) == 16
        for path, wheel in wheels:
            assert path.is_file()
            assert not path.is_symlink()
            print('VERIFIED WHEEL:', wheel.filename, wheel.sha256)
        print('Originales Paketinventar: 15/15 OK')
        print('Starte echte isolierte Offline-Installation')
        import installer.supervised_execution_adapter as adapter

        observed_events = []

        def observe_original(module, function_name):
            original = getattr(module, function_name)

            def wrapper(*args, **kwargs):
                phase = kwargs.get("phase", "")
                observed_events.append(
                    (function_name, "BEGIN", phase)
                )

                value = original(*args, **kwargs)

                observed_events.append(
                    (function_name, "END", phase)
                )
                return value

            monkeypatch.setattr(
                module, function_name, wrapper
            )

        observe_original(
            adapter, "execute_supervised_phase"
        )
        observe_original(
            execution, "verify_installation_postcheck"
        )
        observe_original(
            execution, "_validate_execution_postcheck_binding"
        )
        observe_original(
            execution, "_register_live_execution_result"
        )

        registrations = []
        real_postchecks = []
        real_validations = []
        real_phases = []
        authorization_calls = []

        original_postcheck = execution.verify_installation_postcheck
        original_validation = execution._validate_execution_postcheck_binding
        original_phase = adapter.execute_supervised_phase

        def forbidden_authorization(*args, **kwargs):
            authorization_calls.append(True)
            pytest.fail("Unexpected legacy authorization.")

        def check_phase(candidate, *args, **kwargs):
            assert candidate is preparation
            persistent = inspect_transaction(control)
            assert persistent.state == "execution_started"
            assert persistent.revision == 2
            assert persistent.transaction_id == initial.transaction_id
            assert not execution._LIVE_EXECUTION_RESULTS

            phase = kwargs["phase"]
            assert phase == (
                "offline_bootstrap",
                "offline_dependencies",
                "dependency_check",
            )[len(real_phases)]

            value = original_phase(candidate, *args, **kwargs)
            real_phases.append(phase)
            return value

        def check_postcheck(candidate, wheel_records):
            assert candidate == preparation.preflight
            assert len(real_phases) == 3

            persistent = inspect_transaction(control)
            assert persistent.transaction_id == initial.transaction_id
            assert persistent.installation_authorized is False
            assert persistent.network_authorized is False

            assert type(wheel_records) is tuple
            assert len(wheel_records) == 16

            assert {
                (wheel.filename, wheel.sha256)
                for path, wheel in wheel_records
            } == expected

            assert {
                path for path, wheel in wheel_records
            } == set(paths)

            for path, wheel in wheel_records:
                assert type(wheel) is VerifiedWheel
                assert path.is_file()
                assert not path.is_symlink()
                assert wheel.filename == path.name
                assert wheel.size == path.stat().st_size
                assert wheel.identity == parse_wheel_filename(path.name)
                assert wheel.sha256 == hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()

            if not real_postchecks:
                assert persistent.state == "execution_started"
                assert persistent.revision == 2
                assert not execution._LIVE_EXECUTION_RESULTS
            else:
                assert len(real_postchecks) == 1
                assert persistent.state == "execution_verified"
                assert persistent.revision == 3
                assert len(registrations) == 1
                registered = execution._LIVE_EXECUTION_RESULTS.get(
                    id(preparation)
                )
                assert registered is not None
                assert registered[0] is preparation
                assert registered[1] is registrations[0]

            value = original_postcheck(candidate, wheel_records)

            if real_postchecks:
                assert value == real_postchecks[0]
                assert value is not real_postchecks[0]

            real_postchecks.append(value)
            return value

        def check_validation(result, candidate, root):
            assert type(result) is execution.ExecutionIntegrationResult
            assert candidate == preparation.preflight
            assert result.program_root == root
            assert result.completed_phases == (
                "offline_bootstrap",
                "offline_dependencies",
                "dependency_check",
                "installation_postcheck",
            )
            assert result.execution_performed is True
            assert result.installation_complete is False
            assert result.startup_authorized is False
            assert result.production_authorized is False

            value = original_validation(result, candidate, root)
            real_validations.append(result)
            return value

        monkeypatch.setattr(
            execution,
            "require_execution_authorization",
            forbidden_authorization,
        )
        monkeypatch.setattr(
            adapter,
            "execute_supervised_phase",
            check_phase,
        )
        monkeypatch.setattr(
            execution,
            "verify_installation_postcheck",
            check_postcheck,
        )
        monkeypatch.setattr(
            execution,
            "_validate_execution_postcheck_binding",
            check_validation,
        )
        registration_attempts = []
        original_register = execution._register_live_execution_result

        def observe_registration(*args, **kwargs):
            before = inspect_transaction(control)
            assert before.state == 'execution_started'
            assert before.revision == 2
            assert before.transaction_id == preparation.transaction.transaction_id
            assert not execution._LIVE_EXECUTION_RESULTS
            assert not registration_attempts
            assert len(real_phases) == 3
            assert len(real_postchecks) == 1
            assert not authorization_calls

            registration_attempts.append(True)
            value = original_register(*args, **kwargs)
            registered = execution._LIVE_EXECUTION_RESULTS.get(id(preparation))
            assert registered is not None
            assert registered[0] is preparation
            registered_result = registered[1]
            assert registered_result.postcheck.complete_inventory_verified is True
            assert registered_result.postcheck.generated_scripts_verified is True
            assert registered_result.postcheck.execution_verified is True
            registrations.append(registered_result)
            print('REAL RESULT REGISTRATION: OK')
            return value
        monkeypatch.setattr(execution, '_register_live_execution_result', observe_registration)
        result = execution.execute_verified_installation(preflight, preparation.bootstrap_session, preparation.dependency_session, wheels, confirmed=True, timeout=300, live_preparation=preparation, local_backend_sha256=backend_digest)
        assert len(registration_attempts) == 1
        assert len(registrations) == 1
        assert registrations[0] is result
        registered = execution._LIVE_EXECUTION_RESULTS.get(id(preparation))
        assert registered is not None
        assert registered[0] is preparation
        assert registered[1] is result
        current = inspect_transaction(control)
        assert current.state == 'execution_verified'
        assert current.revision == 3
        assert current.transaction_id == preparation.transaction.transaction_id
        print('ORIGINAL RESULT IDENTITY: OK')
        print('PERSISTENT REGISTRATION STATE: OK')
        assert result.completed_phases == ('offline_bootstrap', 'offline_dependencies', 'dependency_check', 'installation_postcheck')
        assert result.execution_performed is True
        assert result.installation_complete is False
        assert result.startup_authorized is False
        assert result.production_authorized is False
        evidence = result.postcheck
        for field in ('package_inventory_verified', 'unchanged_wheel_files_verified', 'site_packages_paths_verified', 'complete_inventory_verified', 'generated_scripts_verified', 'execution_verified'):
            assert getattr(evidence, field) is True, field
            print('VERIFIED:', field)
        for field in ('release_authentication_verified', 'installation_complete', 'startup_authorized', 'production_authorized'):
            assert getattr(evidence, field) is False, field
        assert evidence.expected_files
        assert evidence.generated_script_records
        assert evidence.environment_path_inventory
        assert evidence.program_root == program
        assert evidence.environment_root == program / '.venv'
        print('Verifizierte Dateien:', len(evidence.expected_files))
        print('Verifizierte Skripte:', len(evidence.generated_script_records))
        for path, wheel in wheels:
            assert hashlib.sha256(path.read_bytes()).hexdigest() == wheel.sha256
        print('Wheel-Integritaet nach Installation: OK')
        assert execution.require_live_execution_result(preparation, result) is result

        assert len(real_phases) == 3
        assert len(real_postchecks) == 1
        assert len(registrations) == 1
        assert not authorization_calls

        with pytest.raises(execution.ExecutionIntegrationError):
            execution.require_live_execution_result(
                preparation,
                replace(result),
            )

        print("RECONSTRUCTED RESULT REJECTED: OK")

        with pytest.raises(
            execution.ExecutionIntegrationError,
            match="Execution result already registered",
        ):
            execution.execute_verified_installation(
                preflight,
                preparation.bootstrap_session,
                preparation.dependency_session,
                wheels,
                confirmed=True,
                timeout=300,
                live_preparation=preparation,
                local_backend_sha256=backend_digest,
            )

        assert len(real_phases) == 3
        assert len(registrations) == 1
        assert not authorization_calls

        assert execution.require_live_execution_result(
            preparation,
            result,
        ) is result

        print("DUPLICATE EXECUTION REJECTED: OK")
        print("ORIGINAL RESULT PRESERVED: OK")
        verified = inspect_transaction(control)
        assert verified.state == 'execution_verified'
        assert verified.revision == 3
        assert verified.transaction_id == initial.transaction_id
        assert verified.installation_authorized is False
        assert verified.network_authorized is False
        print('Echte Offline-Installation abgeschlossen: OK')
        print('Persistente Ausfuehrungsevidenz: OK')
    assert len(real_postchecks) == 2
    assert real_postchecks[0] == real_postchecks[1]
    assert real_postchecks[0] is not real_postchecks[1]
    assert len(real_phases) == 3
    assert len(registrations) == 1
    assert real_validations
    assert not authorization_calls

    with pytest.raises(execution.ExecutionIntegrationError):
        execution.require_live_execution_result(
            preparation,
            result,
        )

    print("EXPIRED RESULT REJECTED: OK")
    print("INDEPENDENT POSTCHECK COMPARISON: OK")

    final = inspect_transaction(control)
    assert final.preparation_only is True
    assert final.state == 'recovery_required'
    assert final.revision == 4
    assert final.transaction_id == initial.transaction_id
    assert final.installation_authorized is False
    assert final.network_authorized is False
    assert final.execution_performed is False
    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()
    assert not integration._LIVE_PREPARATIONS
    assert not integration._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS
    with runtime_instance_lock(runtime, create=False):
        pass
    print('Unabhaengige Abschlusspruefung: OK')
    print('Private Sessions bereinigt: OK')
    print('Laufzeitreservierung freigegeben: OK')
    print('Keine Produktionsautorisierung: OK')


    phase_events = [
        event for event in observed_events
        if event[0] == "execute_supervised_phase"
    ]

    assert phase_events == [
        ("execute_supervised_phase", boundary, phase)
        for phase in (
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
        )
        for boundary in ("BEGIN", "END")
    ]

    register_begin = observed_events.index(
        ("_register_live_execution_result", "BEGIN", "")
    )
    register_end = observed_events.index(
        ("_register_live_execution_result", "END", "")
    )

    postcheck_ends = [
        index for index, event in enumerate(observed_events)
        if event == ("verify_installation_postcheck", "END", "")
    ]

    assert len(postcheck_ends) == 2
    assert postcheck_ends[0] < register_begin
    assert register_begin < register_end < postcheck_ends[1]

    print("REGISTRATION ORDER VERIFIED: OK")
    print("LEGACY AUTHORIZATION CALLS: 0")




@pytest.mark.parametrize("fail_at", (1, 2, 3))
def test_failed_execution_attempt_cannot_repeat(
    bundled_local_transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
    monkeypatch,
    fail_at,
):
    from types import SimpleNamespace

    import subprocess
    import installer.execution_integration as execution

    from app.core.instance_lock import runtime_instance_lock

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    arguments = dict(bundled_local_transaction_arguments)
    runtime = protected_controller_runtime
    arguments["runtime_root"] = runtime

    control = arguments["transaction_control"]

    processes = []

    import installer.supervised_execution_adapter as adapter
    import installer.process_supervisor_execution as supervisor

    original_popen = subprocess.Popen
    original_diagnostic = supervisor.run_supervised_installer_process
    diagnostics = []

    def diagnostic_only(candidate, *args, **kwargs):
        assert candidate is preparation
        assert kwargs["phase"] == "runtime_scheme_probe"
        assert len(diagnostics) == 0

        with monkeypatch.context() as scoped:
            scoped.setattr(subprocess, "Popen", original_popen)
            result = original_diagnostic(candidate, *args, **kwargs)

        assert result.returncode == 0
        diagnostics.append(result)
        print("REAL RUNTIME DIAGNOSTIC: OK")
        return result

    def simulated_phase(candidate, *args, **kwargs):
        assert candidate is preparation
        assert kwargs["local_confirmed"] is True
        assert kwargs["local_runtime_result"] is not None
        assert len(diagnostics) == 1

        phase = kwargs["phase"]
        expected_phases = (
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
        )

        assert phase == expected_phases[len(processes)]

        result = simulated_process(
            phase,
            cwd=candidate.preflight.program_root,
            env={"PIP_NO_INDEX": "1"},
            timeout=kwargs["timeout"],
        )

        if result.returncode != 0:
            raise execution.ExecutionIntegrationError(
                "Installation process failed"
            )

        return result

    monkeypatch.setattr(
        supervisor,
        "run_supervised_installer_process",
        diagnostic_only,
    )

    monkeypatch.setattr(
        adapter,
        "execute_supervised_phase",
        simulated_phase,
    )
    authorization_calls = []

    class AbortTest(RuntimeError):
        pass

    def simulated_authorization(candidate):
        assert candidate == preparation.preflight

        authorization_calls.append(candidate)

    def simulated_process(command, *, cwd, env, timeout):
        persistent = inspect_transaction(control)

        assert persistent.state == "execution_started"
        assert persistent.revision == 2

        assert (
            persistent.transaction_id
            == preparation.transaction.transaction_id
        )

        assert persistent.installation_authorized is False
        assert persistent.execution_performed is False

        assert cwd == preparation.preflight.program_root
        assert env["PIP_NO_INDEX"] == "1"

        assert (
            execution._LIVE_EXECUTION_ATTEMPTS[
                id(preparation)
            ] is preparation
        )

        processes.append(command)

        return SimpleNamespace(
            returncode=(
                1 if len(processes) == fail_at else 0
            )
        )

    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected process or postcheck.")

    monkeypatch.setattr(
        execution,
        "require_execution_authorization",
        simulated_authorization,
    )

    monkeypatch.setattr(
        execution,
        "run_installer_process",
        simulated_process,
    )

    monkeypatch.setattr(
        execution,
        "verify_installation_postcheck",
        forbidden,
    )

    monkeypatch.setattr(
        subprocess,
        "Popen",
        forbidden,
    )

    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    with pytest.raises(
        (AbortTest, SharedRuntimeReservationError)
    ) as failure:

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            state = inspect_transaction(control)

            def execute():
                return execution.execute_verified_installation(
                    preparation.preflight,
                    preparation.bootstrap_session,
                    preparation.dependency_session,
                    (),
                    confirmed=True,
                    local_backend_sha256="523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6",
                    live_preparation=preparation,
                )

            with pytest.raises(
                execution.ExecutionIntegrationError,
                match="Installation process failed",
            ):
                execute()

            assert len(processes) == fail_at

            assert not execution._LIVE_EXECUTION_RESULTS

            assert (
                execution._LIVE_EXECUTION_ATTEMPTS[
                    id(preparation)
                ] is preparation
            )

            assert len(diagnostics) == 1
            assert not authorization_calls

            previous_authorizations = len(
                authorization_calls
            )

            for _ in range(3):
                with pytest.raises(
                    execution.ExecutionIntegrationError,
                    match="Execution attempt already claimed",
                ):
                    execute()

            assert len(processes) == fail_at
            assert len(diagnostics) == 1

            assert len(
                authorization_calls
            ) == previous_authorizations

            assert not execution._LIVE_EXECUTION_RESULTS

            assert len(
                protected_controller_observations["captures"]
            ) == 1

            assert inspect_transaction(control).state == "execution_started"
            assert inspect_transaction(control).revision == 2
            assert (
                inspect_transaction(control).transaction_id
                == state.transaction_id
            )

            print(
                f"PASSED: Phase {fail_at} failed; "
                "three retry attempts rejected."
            )

            print(
                "PASSED: No additional authorization "
                "or installer process invoked."
            )

            # Propagate the failed operation so the
            # existing controller persists aborted.
            raise AbortTest(
                "Intentional failed-attempt transaction abort."
            )

    cause = failure.value
    causes = []

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        type(item) is AbortTest
        for item in causes
    )

    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    aborted = inspect_transaction(control)

    assert aborted.state == "recovery_required"
    assert aborted.revision == 3
    assert aborted.transaction_id == state.transaction_id
    assert aborted.execution_performed is False
    assert aborted.installation_authorized is False

    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    with runtime_instance_lock(runtime, create=False):
        pass

    print(
        "PASSED: Failed attempt registry, sessions "
        "and reservation cleaned up."
    )


def test_denied_execution_attempt_cannot_repeat(
    bundled_local_transaction_arguments,
    protected_controller_runtime,
    monkeypatch,
):
    import installer.execution_integration as execution

    arguments = dict(bundled_local_transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    calls = []

    def forbidden(*args, **kwargs):
        calls.append(args)
        pytest.fail("Unauthorized process invoked.")

    monkeypatch.setattr(
        execution,
        "run_installer_process",
        forbidden,
    )

    import subprocess
    import installer.supervised_execution_adapter as adapter
    import installer.process_supervisor_execution as supervisor

    diagnostic_calls = []

    class DiagnosticDenied(execution.ExecutionIntegrationError):
        pass

    def denied_diagnostic(candidate, **kwargs):
        assert candidate is preparation
        assert kwargs["phase"] == "runtime_scheme_probe"
        assert kwargs["expected_backend_sha256"] == (
            "523da3e7399044be5163aee6f57a77a6"
            "bef7454376e28f0a0627920bae1b76b6"
        )
        diagnostic_calls.append(candidate)
        raise DiagnosticDenied("Intentional runtime diagnostic denial.")

    monkeypatch.setattr(
        supervisor,
        "run_supervised_installer_process",
        denied_diagnostic,
    )

    monkeypatch.setattr(
        adapter,
        "execute_supervised_phase",
        forbidden,
    )

    monkeypatch.setattr(
        subprocess,
        "Popen",
        forbidden,
    )

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )
    from installer.execution_integration import (
        ExecutionIntegrationError,
    )

    with pytest.raises(
        (ExecutionIntegrationError, SharedRuntimeReservationError),
    ) as completion_failure:
        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            def execute():
                return execution.execute_verified_installation(
                    preparation.preflight,
                    preparation.bootstrap_session,
                    preparation.dependency_session,
                    (),
                    confirmed=True,
                    live_preparation=preparation,
                    local_backend_sha256='523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6',
                )

            # Preserve the actual production authorization gate.
            with pytest.raises(Exception) as direct:
                execution.require_execution_authorization(
                    preparation.preflight
                )

            assert not isinstance(
                direct.value,
                AssertionError,
            )

            with pytest.raises(DiagnosticDenied) as blocked:
                execute()

            assert str(blocked.value) == (
                "Intentional runtime diagnostic denial."
            )
            assert diagnostic_calls == [preparation]
            assert not execution._LIVE_EXECUTION_RESULTS
            print("PASSED: Local diagnostic denial preserved.")

            assert (
                execution._LIVE_EXECUTION_ATTEMPTS[
                    id(preparation)
                ] is preparation
            )

            with pytest.raises(
                execution.ExecutionIntegrationError,
                match="Execution attempt already claimed",
            ):
                execute()

            assert diagnostic_calls == [preparation]
            assert not calls
            assert not execution._LIVE_EXECUTION_RESULTS

            print("PASSED: Actual authorization denial preserved.")
            print("PASSED: Denied attempt cannot be repeated.")


    cause = completion_failure.value
    causes = []

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        isinstance(item, ExecutionIntegrationError)
        and str(item) == (
            "Incomplete execution attempt prevents completion."
        )
        for item in causes
    ), causes

    assert inspect_transaction(
        arguments["transaction_control"]
    ).state == "aborted"

    print("PASSED: Caught authorization denial forces abort.")

    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    print("PASSED: Denied attempt registry cleaned up.")




@pytest.mark.parametrize("fail_at", (1, 2, 3))
def test_caught_execution_failure_forces_abort(
    bundled_local_transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
    monkeypatch,
    fail_at,
):
    from types import SimpleNamespace

    import subprocess
    import installer.execution_integration as execution

    from app.core.instance_lock import runtime_instance_lock

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    arguments = dict(bundled_local_transaction_arguments)
    runtime = protected_controller_runtime
    arguments["runtime_root"] = runtime

    control = arguments["transaction_control"]

    processes = []

    import installer.supervised_execution_adapter as adapter
    import installer.process_supervisor_execution as supervisor

    original_popen = subprocess.Popen
    original_diagnostic = supervisor.run_supervised_installer_process
    diagnostics = []

    def diagnostic_only(candidate, *args, **kwargs):
        assert candidate is preparation
        assert kwargs["phase"] == "runtime_scheme_probe"
        assert len(diagnostics) == 0

        with monkeypatch.context() as scoped:
            scoped.setattr(subprocess, "Popen", original_popen)
            result = original_diagnostic(candidate, *args, **kwargs)

        assert result.returncode == 0
        diagnostics.append(result)
        print("REAL RUNTIME DIAGNOSTIC: OK")
        return result

    def simulated_phase(candidate, *args, **kwargs):
        assert candidate is preparation
        assert kwargs["local_confirmed"] is True
        assert kwargs["local_runtime_result"] is not None
        assert len(diagnostics) == 1

        phase = kwargs["phase"]
        expected_phases = (
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
        )

        assert phase == expected_phases[len(processes)]

        result = simulated_process(
            phase,
            cwd=candidate.preflight.program_root,
            env={"PIP_NO_INDEX": "1"},
            timeout=kwargs["timeout"],
        )

        if result.returncode != 0:
            raise execution.ExecutionIntegrationError(
                "Installation process failed"
            )

        return result

    monkeypatch.setattr(
        supervisor,
        "run_supervised_installer_process",
        diagnostic_only,
    )

    monkeypatch.setattr(
        adapter,
        "execute_supervised_phase",
        simulated_phase,
    )

    authorizations = []

    def simulated_authorization(candidate):
        assert candidate == preparation.preflight

        authorizations.append(candidate)

    def simulated_process(command, *, cwd, env, timeout):
        persistent = inspect_transaction(control)

        assert persistent.state == "execution_started"
        assert persistent.revision == 2

        assert (
            persistent.transaction_id
            == preparation.transaction.transaction_id
        )

        assert persistent.installation_authorized is False
        assert persistent.execution_performed is False

        assert cwd == preparation.preflight.program_root
        assert env["PIP_NO_INDEX"] == "1"

        processes.append(command)

        return SimpleNamespace(
            returncode=(
                1 if len(processes) == fail_at else 0
            )
        )

    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected real process or postcheck.")

    monkeypatch.setattr(
        execution,
        "require_execution_authorization",
        simulated_authorization,
    )

    monkeypatch.setattr(
        execution,
        "run_installer_process",
        simulated_process,
    )

    monkeypatch.setattr(
        execution,
        "verify_installation_postcheck",
        forbidden,
    )

    monkeypatch.setattr(
        subprocess,
        "Popen",
        forbidden,
    )

    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    reached_normal_exit = False

    with pytest.raises(
        (
            execution.ExecutionIntegrationError,
            SharedRuntimeReservationError,
        )
    ) as failure:

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            state = inspect_transaction(control)

            assert state.state == "preflight_verified"

            with pytest.raises(
                execution.ExecutionIntegrationError,
                match="Installation process failed",
            ):
                execution.execute_verified_installation(
                    preparation.preflight,
                    preparation.bootstrap_session,
                    preparation.dependency_session,
                    (),
                    confirmed=True,
                    local_backend_sha256="523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6",
                    live_preparation=preparation,
                )

            assert len(processes) == fail_at
            assert len(diagnostics) == 1
            assert not authorizations

            print("REAL RUNTIME DIAGNOSTIC VERIFIED")
            print("LEGACY AUTHORIZATION CALLS: 0")

            assert (
                execution._LIVE_EXECUTION_ATTEMPTS[
                    id(preparation)
                ] is preparation
            )

            assert not execution._LIVE_EXECUTION_RESULTS

            assert inspect_transaction(control).state == "execution_started"
            assert inspect_transaction(control).revision == 2
            assert (
                inspect_transaction(control).transaction_id
                == state.transaction_id
            )

            assert len(
                protected_controller_observations["captures"]
            ) == 1

            reached_normal_exit = True

            print(
                f"PASSED: Phase {fail_at} failure caught "
                "by caller; normal context exit attempted."
            )

            # Deliberately do not propagate the process error.
            # The controller itself must reject completion.

    assert reached_normal_exit is True

    cause = failure.value
    causes = []

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        isinstance(
            item,
            execution.ExecutionIntegrationError,
        )
        and str(item) == (
            "Incomplete execution attempt prevents completion."
        )
        for item in causes
    ), causes

    assert not any(
        isinstance(item, AssertionError)
        for item in causes
    ), causes

    aborted = inspect_transaction(control)

    assert aborted.state == "recovery_required"
    assert aborted.revision == 3
    assert aborted.transaction_id == state.transaction_id
    assert aborted.execution_performed is False
    assert aborted.installation_authorized is False
    assert aborted.network_authorized is False

    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    assert len(processes) == fail_at
    assert len(diagnostics) == 1
    assert not authorizations

    print("NO ADDITIONAL DIAGNOSTIC OR INSTALLER PROCESS")
    print("FORCED RECOVERY STATE VERIFIED")

    with runtime_instance_lock(runtime, create=False):
        pass

    print(
        "PASSED: Controller independently rejected completion."
    )

    print(
        "PASSED: Original transaction persisted as recovery_required."
    )

    print(
        "PASSED: Registries, private sessions "
        "and runtime reservation released."
    )


def test_preparation_without_execution_still_completes(
    transaction_arguments,
    protected_controller_runtime,
):
    import installer.execution_integration as execution

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    control = arguments["transaction_control"]

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        state = inspect_transaction(control)

        assert state.state == "preflight_verified"

        assert not execution._LIVE_EXECUTION_ATTEMPTS
        assert not execution._LIVE_EXECUTION_RESULTS

    completed = inspect_transaction(control)

    assert completed.state == "preparation_complete"
    assert completed.transaction_id == state.transaction_id
    assert completed.execution_performed is False
    assert completed.installation_authorized is False

    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    print("PASSED: Preparation without execution still completes.")




@pytest.mark.parametrize("verified", (False, True))
def test_controller_persistent_execution_state_advancement(
    transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
    verified,
):
    from dataclasses import replace

    import installer.transaction_integration as integration

    from installer.installation_transaction import (
        InstallationTransactionError,
    )

    from app.core.instance_lock import runtime_instance_lock

    arguments = dict(transaction_arguments)
    runtime = protected_controller_runtime
    arguments["runtime_root"] = runtime

    control = arguments["transaction_control"]

    assert not integration._LIVE_STATE_ADVANCERS

    from installer.execution_integration import (
        ExecutionIntegrationError,
    )

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    with pytest.raises(
        SharedRuntimeReservationError
    ) as failure:

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            initial = inspect_transaction(control)

            assert initial.state == "preflight_verified"
            assert initial.revision == 1

            with pytest.raises(integration.TransactionIntegrationError):
                integration._advance_live_execution_state(
                    replace(preparation),
                    "execution_started",
                )

            assert inspect_transaction(control) == initial

            started = integration._advance_live_execution_state(
                preparation,
                "execution_started",
            )

            assert started.state == "execution_started"
            assert started.revision == 2
            assert started.transaction_id == initial.transaction_id
            assert inspect_transaction(control) == started

            assert integration.verify_live_preparation(
                preparation
            ) is preparation

            assert preparation.transaction == initial

            with pytest.raises(InstallationTransactionError):
                integration._advance_live_execution_state(
                    preparation,
                    "execution_started",
                )

            assert inspect_transaction(control) == started

            if verified:
                updated = integration._advance_live_execution_state(
                    preparation,
                    "execution_verified",
                )

                assert updated.state == "execution_verified"
                assert updated.revision == 3
                assert updated.transaction_id == initial.transaction_id

                assert inspect_transaction(control) == updated

                assert integration.verify_live_preparation(
                    preparation
                ) is preparation

            assert len(
                protected_controller_observations["captures"]
            ) == 1

            assert not inspect_transaction(
                control
            ).installation_authorized

            print(
                "PASSED: Original controller evidence preserved; "
                f"verified={verified}."
            )

    if verified:
        expected_type = ExecutionIntegrationError
        expected_message = (
            "Completed execution registration required."
        )
    else:
        expected_type = integration.TransactionIntegrationError
        expected_message = (
            "Incomplete persistent execution."
        )

    cause = failure.value
    causes = []

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    for item in causes:
        print(
            "EXCEPTION:",
            type(item).__name__,
            str(item),
        )

    assert any(
        type(item) is expected_type
        and str(item) == expected_message
        for item in causes
    ), causes

    print(
        "PASSED: Exact incomplete execution rejection:",
        expected_message,
    )

    recovered = inspect_transaction(control)

    assert recovered.state == "recovery_required"
    assert recovered.revision == (4 if verified else 3)
    assert recovered.transaction_id == initial.transaction_id

    assert recovered.preparation_only is True
    assert recovered.installation_authorized is False
    assert recovered.network_authorized is False
    assert recovered.execution_performed is False

    print(
        "PASSED: Persistent recovery state:",
        recovered.state,
        "revision",
        recovered.revision,
    )

    assert not integration._LIVE_STATE_ADVANCERS
    assert not integration._LIVE_PREPARATIONS

    with pytest.raises(integration.TransactionIntegrationError):
        integration._advance_live_execution_state(
            preparation,
            "execution_verified",
        )

    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    with runtime_instance_lock(runtime, create=False):
        pass

    print("PASSED: Persistent recovery state preserved.")
    print("PASSED: Expired advancement callback rejected.")
    print("PASSED: Sessions and reservation released.")


def test_controller_state_advancement_exception_cleanup(
    transaction_arguments,
    protected_controller_runtime,
):
    import installer.transaction_integration as integration

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    control = arguments["transaction_control"]

    class InjectedFailure(RuntimeError):
        pass

    with pytest.raises(
        (InjectedFailure, SharedRuntimeReservationError)
    ) as failure:

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            started = integration._advance_live_execution_state(
                preparation,
                "execution_started",
            )

            assert inspect_transaction(control) == started

            raise InjectedFailure(
                "Injected persistent execution failure."
            )

    cause = failure.value
    causes = []

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        type(item) is InjectedFailure
        for item in causes
    )

    recovered = inspect_transaction(control)

    assert recovered.state == "recovery_required"
    assert recovered.transaction_id == started.transaction_id
    assert recovered.revision == 3

    assert not integration._LIVE_STATE_ADVANCERS
    assert not integration._LIVE_PREPARATIONS

    print("PASSED: Exception preserves persistent recovery.")
    print("PASSED: Advancement callback cleaned up.")




@pytest.mark.parametrize(
    "phase,revision",
    (
        ("execution_started", 2),
        ("execution_verified", 3),
        ("recovery_required", 3),
        ("recovery_required", 4),
    ),
)
def test_persistent_controller_restart_block(
    transaction_arguments,
    protected_controller_runtime,
    monkeypatch,
    phase,
    revision,
):
    import installer.transaction_integration as integration
    import installer.execution_integration as execution

    from installer.installation_transaction import (
        TransactionState,
        InstallationTransactionError,
        JOURNAL_NAME,
        encode_transaction,
        inspect_transaction,
        preparation_transaction,
    )

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    from app.core.instance_lock import runtime_instance_lock

    arguments = dict(transaction_arguments)

    runtime = protected_controller_runtime

    arguments["runtime_root"] = runtime

    control = arguments["transaction_control"]

    # Establish the existing transaction storage and lock
    # through the actual journal API.

    with preparation_transaction(
        control,
        "install",
    ) as transaction:

        transaction.transition("preflight_verified")
        transaction.transition("preparation_complete")

        transaction_id = transaction.state.transaction_id

    # Seed a valid interrupted journal in the isolated
    # test fixture. No production files are modified.

    interrupted = TransactionState(
        transaction_id=transaction_id,
        operation="install",
        state=phase,
        revision=revision,
    )

    journal = control / JOURNAL_NAME

    journal.write_bytes(
        encode_transaction(interrupted)
    )

    journal.chmod(0o600)

    original_bytes = journal.read_bytes()

    assert inspect_transaction(control) == interrupted

    calls = []

    def forbidden(*args, **kwargs):
        calls.append("unexpected")
        pytest.fail(
            "Recovery-blocked controller reached preparation."
        )

    monkeypatch.setattr(
        integration,
        "prepare_bootstrap_session",
        forbidden,
    )

    monkeypatch.setattr(
        integration,
        "prepare_installation_session",
        forbidden,
    )

    monkeypatch.setattr(
        execution,
        "run_installer_process",
        forbidden,
    )

    monkeypatch.setattr(
        execution,
        "require_execution_authorization",
        forbidden,
    )

    registries = (
        integration._LIVE_PREPARATIONS,
        integration._LIVE_STATE_ADVANCERS,
        execution._LIVE_EXECUTION_ATTEMPTS,
        execution._LIVE_EXECUTION_RESULTS,
    )

    assert all(not registry for registry in registries)

    for attempt in range(3):

        with pytest.raises(
            (
                InstallationTransactionError,
                SharedRuntimeReservationError,
            )
        ) as failure:

            with prepare_verified_transaction(
                **arguments,
                operation="install",
            ):
                pytest.fail(
                    "Interrupted installation was reopened."
                )

        cause = failure.value
        causes = []

        while cause is not None:
            causes.append(cause)
            cause = cause.__cause__

        assert any(
            isinstance(item, InstallationTransactionError)
            and "Interrupted transaction requires recovery"
                in str(item)
            for item in causes
        ), causes

        assert journal.read_bytes() == original_bytes

        assert inspect_transaction(control) == interrupted

        assert not calls

        assert all(
            not registry for registry in registries
        )

        # The rejected controller must release its
        # runtime reservation on every attempt.

        with runtime_instance_lock(
            runtime,
            create=False,
        ):
            pass

        print(
            "PASSED: Restart rejected:",
            phase,
            "revision",
            revision,
            "attempt",
            attempt + 1,
        )

    print("PASSED: Original journal bytes preserved.")
    print("PASSED: Original transaction identity preserved.")
    print("PASSED: No bootstrap or dependency session entered.")
    print("PASSED: No execution authorization invoked.")
    print("PASSED: No installer process invoked.")
    print("PASSED: All live registries remain empty.")
    print("PASSED: Runtime reservation released.")




@pytest.mark.parametrize(
    "crash_phase",
    (1, 2, 3, 4),
)
def test_actual_execution_controller_process_crash(
    bundled_local_transaction_arguments,
    protected_controller_runtime,
    monkeypatch,
    crash_phase,
):
    import hashlib
    import json
    import os
    import signal
    import time

    from types import SimpleNamespace

    import installer.execution_integration as execution
    import installer.transaction_integration as integration

    from installer.installation_transaction import (
        JOURNAL_NAME,
        InstallationTransactionError,
        inspect_transaction,
    )

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    from app.core.instance_lock import runtime_instance_lock

    arguments = dict(bundled_local_transaction_arguments)
    runtime = protected_controller_runtime

    arguments["runtime_root"] = runtime

    control = arguments["transaction_control"]

    journal = control / JOURNAL_NAME

    expected_state = (
        "execution_verified"
        if crash_phase == 4
        else "execution_started"
    )

    expected_revision = (
        3 if crash_phase == 4 else 2
    )

    evidence_path = control.parent / (
        "crash-evidence-" + str(crash_phase) + ".json"
    )

    def terminate_at_boundary(preparation, calls):

        current = inspect_transaction(control)

        assert current.state == expected_state
        assert current.revision == expected_revision

        assert (
            current.transaction_id
            == preparation.transaction.transaction_id
        )

        assert current.preparation_only is True
        assert current.installation_authorized is False
        assert current.network_authorized is False
        assert current.execution_performed is False

        evidence = {
            "transaction_id": current.transaction_id,
            "state": current.state,
            "revision": current.revision,
            "journal_sha256": hashlib.sha256(
                journal.read_bytes()
            ).hexdigest(),
            "process_calls": calls,
            "bootstrap_root": str(
                preparation.bootstrap_session_root
            ),
            "dependency_root": str(
                preparation.dependency_session_root
            ),
        }

        with evidence_path.open(
            "x",
            encoding="utf-8",
        ) as stream:

            json.dump(evidence, stream)

            stream.flush()
            os.fsync(stream.fileno())

        os.kill(os.getpid(), signal.SIGKILL)

        os._exit(99)

    def child_execution():
        calls = 0

        import installer.supervised_execution_adapter as adapter
        from installer import execution_integration as execution

        def forbidden_authorization(*args, **kwargs):
            pytest.fail("Unexpected legacy authorization.")

        monkeypatch.setattr(
            execution,
            "require_execution_authorization",
            forbidden_authorization,
        )

        import hashlib
        from installer import transaction_integration as integration
        from installer.wheel_storage import VerifiedWheel, parse_wheel_filename
        from app.core.instance_lock import runtime_instance_lock

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            preflight = preparation.preflight
            initial = inspect_transaction(control)
            assert initial.state == 'preflight_verified'
            assert initial.revision == 1
            assert integration.verify_live_preparation(preparation) is preparation
            assert preflight.bootstrap_packages == ('pip',)
            assert len(preflight.dependency_packages) == 15
            assert len(preflight.inventory.wheels) == 16
            paths = tuple(sorted(preparation.bootstrap_session.wheel_root.glob('*.whl'))) + tuple(sorted(preparation.dependency_session.wheel_root.glob('*.whl')))
            assert len(paths) == 16
            wheels = tuple(((path, VerifiedWheel(filename=path.name, identity=parse_wheel_filename(path.name), size=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())) for path in paths))
            expected = {(item.filename, item.sha256) for item in preflight.inventory.wheels}
            actual = {(wheel.filename, wheel.sha256) for path, wheel in wheels}
            assert actual == expected
            assert len(actual) == 16
            for path, wheel in wheels:
                assert path.is_file()
                assert not path.is_symlink()
                print('VERIFIED WHEEL:', wheel.filename, wheel.sha256)
            print('Originales Paketinventar: 15/15 OK')
            print('Starte echte isolierte Offline-Installation')

            original_phase = adapter.execute_supervised_phase

            def observe_phase(candidate, *args, **kwargs):
                nonlocal calls

                assert candidate is preparation

                expected_phases = (
                    "offline_bootstrap",
                    "offline_dependencies",
                    "dependency_check",
                )

                assert kwargs["phase"] == expected_phases[calls]

                current = inspect_transaction(control)

                assert current.state == "execution_started"
                assert current.revision == 2

                assert (
                    current.transaction_id
                    == preparation.transaction.transaction_id
                )

                result = original_phase(candidate, *args, **kwargs)

                calls += 1

                print("REAL PHASE COMPLETED:", calls, flush=True)

                if calls == crash_phase:
                    terminate_at_boundary(preparation, calls)

                return result

            monkeypatch.setattr(
                adapter,
                "execute_supervised_phase",
                observe_phase,
            )

            result = execution.execute_verified_installation(
                preparation.preflight,
                preparation.bootstrap_session,
                preparation.dependency_session,
                wheels,
                confirmed=True,
                timeout=300,
                live_preparation=preparation,
                local_backend_sha256=(
                    "523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6"
                ),
            )

            assert crash_phase == 4
            assert calls == 3

            assert result.postcheck.complete_inventory_verified is True
            assert result.postcheck.generated_scripts_verified is True
            assert result.postcheck.execution_verified is True

            assert execution.require_live_execution_result(
                preparation,
                result,
            ) is result

            terminate_at_boundary(preparation, calls)

    # The forked process inherits only the prepared
    # test fixtures. No active controller reservation
    # or transaction is inherited.

    assert not integration._LIVE_PREPARATIONS
    assert not integration._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    pid = os.fork()

    if pid == 0:

        try:
            child_execution()

        except BaseException:
            import traceback
            traceback.print_exc()
            os._exit(98)

        os._exit(97)

    deadline = time.monotonic() + 360

    status = None

    try:
        while time.monotonic() < deadline:

            finished, current_status = os.waitpid(
                pid,
                os.WNOHANG,
            )

            if finished == pid:
                status = current_status
                break

            time.sleep(0.05)

        assert status is not None, (
            "Crash child exceeded timeout."
        )

    finally:
        if status is None:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

            os.waitpid(pid, 0)

    assert os.WIFSIGNALED(status), status

    assert os.WTERMSIG(status) == signal.SIGKILL

    print(
        "PASSED: Actual controller SIGKILL:",
        crash_phase,
    )

    evidence = json.loads(
        evidence_path.read_text(encoding="utf-8")
    )

    original_bytes = journal.read_bytes()

    assert hashlib.sha256(
        original_bytes
    ).hexdigest() == evidence["journal_sha256"]

    persisted = inspect_transaction(control)

    assert persisted.state == expected_state
    assert persisted.revision == expected_revision

    assert (
        persisted.transaction_id
        == evidence["transaction_id"]
    )

    assert evidence["process_calls"] == min(
        crash_phase,
        3,
    )

    # SIGKILL prevented normal session cleanup.
    # Preserve these directories as crash evidence.

    assert Path(evidence["bootstrap_root"]).is_dir()
    assert Path(evidence["dependency_root"]).is_dir()

    print("PASSED: Private crash sessions preserved.")
    print("PASSED: Persistent execution evidence preserved.")

    forbidden_calls = []

    def forbidden(*args, **kwargs):

        forbidden_calls.append("unexpected")

        pytest.fail(
            "Recovery-blocked controller entered preparation."
        )

    monkeypatch.setattr(
        integration,
        "prepare_bootstrap_session",
        forbidden,
    )

    monkeypatch.setattr(
        integration,
        "prepare_installation_session",
        forbidden,
    )

    monkeypatch.setattr(
        execution,
        "run_installer_process",
        forbidden,
    )

    monkeypatch.setattr(
        execution,
        "require_execution_authorization",
        forbidden,
    )

    with pytest.raises(
        (
            InstallationTransactionError,
            SharedRuntimeReservationError,
        )
    ) as failure:

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ):
            pytest.fail(
                "Crashed execution was reopened."
            )

    cause = failure.value
    causes = []

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        isinstance(item, InstallationTransactionError)
        and "Interrupted transaction requires recovery"
            in str(item)
        for item in causes
    ), causes

    assert not forbidden_calls

    assert journal.read_bytes() == original_bytes

    assert inspect_transaction(control) == persisted

    assert Path(evidence["bootstrap_root"]).is_dir()
    assert Path(evidence["dependency_root"]).is_dir()

    assert not integration._LIVE_PREPARATIONS
    assert not integration._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    with runtime_instance_lock(
        runtime,
        create=False,
    ):
        pass

    print("PASSED: Actual controller restart blocked.")
    print("PASSED: Original journal bytes preserved.")
    print("PASSED: Crash evidence not removed.")
    print("PASSED: No new preparation or execution invoked.")
    print("PASSED: Runtime reservation released.")
    print("PASSED: Production authorization unchanged.")




@pytest.fixture
def actual_offline_transaction_arguments(
    transaction_arguments,
    protected_controller_runtime,
    tmp_path,
):
    import hashlib
    import sys
    import zipfile

    arguments = dict(transaction_arguments)

    arguments["runtime_root"] = (
        protected_controller_runtime
    )

    program = arguments["program_root"]

    assert program.resolve().is_relative_to(
        tmp_path.resolve()
    )

    bootstrap = arguments["bootstrap_source"]

    assert bootstrap.resolve().is_relative_to(
        tmp_path.resolve()
    )

    source = Path(
        "/usr/share/python-wheels/"
        "pip-25.1.1-py3-none-any.whl"
    )

    expected_digest = (
        "2b5bcfb34fdd1ec0c864cb9029e69831cf95a02570382ca56b62bef08c1cbf1d"
    )

    raw = source.read_bytes()

    assert hashlib.sha256(
        raw
    ).hexdigest() == expected_digest

    placeholder = bootstrap / (
        "pip-1.0-py3-none-any.whl"
    )

    assert tuple(bootstrap.iterdir()) == (
        placeholder,
    )

    assert placeholder.is_file()
    assert not placeholder.is_symlink()

    placeholder.unlink()

    actual = bootstrap / source.name

    actual.write_bytes(raw)
    actual.chmod(0o600)

    assert hashlib.sha256(
        actual.read_bytes()
    ).hexdigest() == expected_digest

    dependency = arguments["dependency_source"]

    dependency_wheels = tuple(
        dependency.glob("*.whl")
    )

    assert len(dependency_wheels) == 1

    wheel = dependency_wheels[0]

    assert wheel.name == (
        "example-1.0-py3-none-any.whl"
    )

    with zipfile.ZipFile(wheel) as archive:

        assert archive.testzip() is None

        names = set(archive.namelist())

        assert "example/__init__.py" in names

        for suffix in (
            "METADATA",
            "WHEEL",
            "RECORD",
        ):
            assert (
                "example-1.0.dist-info/" + suffix
            ) in names

    digest = hashlib.sha256(
        wheel.read_bytes()
    ).hexdigest()

    assert arguments["lock_document"] == (
        "example==1.0 --hash=sha256:"
        + digest
        + chr(10)
    ).encode("ascii")

    assert (
        program / "requirements.txt"
    ).read_bytes() == (b"example==1.0" + bytes([10]))

    print("PASSED: Actual pip wheel installed into test source.")
    print("PASSED: Existing dependency wheel metadata verified.")
    print("PASSED: Existing dependency lock hash verified.")
    print("PASSED: Existing requirements preserved.")

    return arguments


def test_actual_offline_controller_wheel_preflight(
    actual_offline_transaction_arguments,
    protected_controller_observations,
):
    import hashlib

    import installer.execution_integration as execution

    from installer.transaction_integration import (
        verify_live_preparation,
    )

    from installer.wheel_storage import (
        VerifiedWheel,
        parse_wheel_filename,
    )

    from app.core.instance_lock import (
        runtime_instance_lock,
    )

    arguments = actual_offline_transaction_arguments

    control = arguments["transaction_control"]
    runtime = arguments["runtime_root"]

    expected_pip_digest = (
        "2b5bcfb34fdd1ec0c864cb9029e69831cf95a02570382ca56b62bef08c1cbf1d"
    )

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        assert verify_live_preparation(
            preparation
        ) is preparation

        current = inspect_transaction(control)

        assert current.state == "preflight_verified"
        assert current.revision == 1

        assert current == preparation.transaction

        assert preparation.installation_authorized is False
        assert preparation.network_authorized is False
        assert preparation.execution_performed is False

        preflight = preparation.preflight

        for field in (
            "shared_environment_verified",
            "dependency_snapshot_verified",
            "combined_destinations_verified",
            "combined_entry_points_verified",
        ):
            assert getattr(preflight, field) is True, field

        print("PASSED: Actual controller preflight verified.")

        bootstrap = preparation.bootstrap_session
        dependencies = preparation.dependency_session

        pip_snapshot = bootstrap.wheel_root / (
            "pip-25.1.1-py3-none-any.whl"
        )

        dependency_snapshot = dependencies.wheel_root / (
            "example-1.0-py3-none-any.whl"
        )

        assert pip_snapshot.is_file()
        assert dependency_snapshot.is_file()

        assert hashlib.sha256(
            pip_snapshot.read_bytes()
        ).hexdigest() == expected_pip_digest

        dependency_digest = hashlib.sha256(
            dependency_snapshot.read_bytes()
        ).hexdigest()

        # Construct postcheck inputs from the original
        # verified private snapshot paths and identities.

        wheels = tuple(
            (
                path,
                VerifiedWheel(
                    filename=path.name,
                    identity=parse_wheel_filename(path.name),
                    size=path.stat().st_size,
                    sha256=hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest(),
                ),
            )
            for path in (
                pip_snapshot,
                dependency_snapshot,
            )
        )

        expected_identities = {
            (item.filename, item.sha256)
            for item in preflight.inventory.wheels
        }

        actual_identities = {
            (wheel.filename, wheel.sha256)
            for path, wheel in wheels
        }

        assert actual_identities == expected_identities

        assert len(expected_identities) == 2

        print("PASSED: Actual combined wheel inventory verified.")

        for path, wheel in wheels:
            print(
                "VERIFIED WHEEL:",
                wheel.filename,
                wheel.sha256,
            )

        bootstrap_command = preflight.bootstrap.command

        dependency_command = (
            dependencies.plan.installation_command
        )

        verification_command = (
            dependencies.plan.verification_command
        )

        assert "--no-index" in bootstrap_command
        assert "--no-deps" in bootstrap_command

        assert "--no-index" in dependency_command
        assert "--no-deps" in dependency_command
        assert "--require-hashes" in dependency_command

        print("BOOTSTRAP COMMAND:", bootstrap_command)
        print("DEPENDENCY COMMAND:", dependency_command)
        print("VERIFICATION COMMAND:", verification_command)

        assert len(
            protected_controller_observations["captures"]
        ) == 1

        assert verify_live_preparation(
            preparation
        ) is preparation

        assert not execution._LIVE_EXECUTION_ATTEMPTS
        assert not execution._LIVE_EXECUTION_RESULTS

        assert inspect_transaction(control) == current

        print("PASSED: Original private snapshot binding retained.")
        print("PASSED: Postcheck wheel identities prepared.")
        print("PASSED: Offline command flags verified.")
        print("PASSED: Production authorization unchanged.")

    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    completed = inspect_transaction(control)

    assert completed.state == "preparation_complete"

    assert (
        completed.transaction_id
        == current.transaction_id
    )

    assert completed.execution_performed is False
    assert completed.installation_authorized is False

    with runtime_instance_lock(
        runtime,
        create=False,
    ):
        pass

    print("PASSED: Private sessions removed.")
    print("PASSED: Runtime reservation released.")
    print("PASSED: Preparation-only transaction completed.")




def test_actual_offline_controller_execution(
    bundled_local_transaction_arguments,
    protected_controller_observations,
    monkeypatch,
    tmp_path,
):
    import hashlib
    from dataclasses import replace
    import os
    import subprocess

    import installer.execution_integration as execution
    import installer.transaction_integration as integration

    from installer.installation_postcheck import (
        InstallationPostcheck,
    )

    from installer.wheel_storage import (
        VerifiedWheel,
        parse_wheel_filename,
    )

    from app.core.instance_lock import (
        runtime_instance_lock,
    )

    arguments = bundled_local_transaction_arguments

    control = arguments["transaction_control"]
    runtime = arguments["runtime_root"]
    program = arguments["program_root"]

    environment_root = program / ".venv"
    interpreter = environment_root / "bin/python"

    assert program.resolve().is_relative_to(
        tmp_path.resolve()
    )

    assert environment_root.resolve().is_relative_to(
        tmp_path.resolve()
    )

    assert control.resolve().is_relative_to(
        tmp_path.resolve()
    )

    assert runtime.resolve().is_relative_to(
        tmp_path.resolve()
    )

    real_authorization = (
        execution.require_execution_authorization
    )

    import installer.supervised_execution_adapter as adapter

    real_process = execution.run_installer_process
    real_phase = adapter.execute_supervised_phase

    real_postcheck = (
        execution.verify_installation_postcheck
    )

    process_results = []
    postcheck_results = []
    authorization_calls = []
    final_postchecks = []

    real_final_verification = (
        execution._verify_completed_execution
    )

    def observe_final_verification(preparation):

        assert inspect_transaction(control).state == (
            "execution_verified"
        )

        result = real_final_verification(preparation)

        assert postcheck_results[0].execution_verified is False
        assert result.postcheck.execution_verified is True

        assert result.postcheck == replace(
            postcheck_results[0],
            execution_verified=True,
        )

        print("PASSED: Expected execution verification transition.")
        print("PASSED: All remaining postcheck fields identical.")

        final_postchecks.append(result)

        print("PASSED: Independent final execution verification.")

        return result

    monkeypatch.setattr(
        execution,
        "_verify_completed_execution",
        observe_final_verification,
    )

    monkeypatch.delenv(
        "ENSUREPIP_OPTIONS",
        raising=False,
    )

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        initial = inspect_transaction(control)

        assert initial.state == "preflight_verified"
        assert initial.revision == 1

        assert initial == preparation.transaction

        preflight = preparation.preflight

        assert preflight.program_root == program

        assert preparation.installation_authorized is False
        assert preparation.network_authorized is False
        assert preparation.execution_performed is False

        bootstrap = preparation.bootstrap_session
        dependencies = preparation.dependency_session

        paths = (
            tuple(sorted(bootstrap.wheel_root.glob("*.whl")))
            + tuple(sorted(dependencies.wheel_root.glob("*.whl")))
        )

        assert len(paths) == 16
        assert len(preflight.inventory.wheels) == 16
        assert preflight.bootstrap_packages == ("pip",)
        assert len(preflight.dependency_packages) == 15

        wheels = tuple(
            (
                path,
                VerifiedWheel(
                    filename=path.name,
                    identity=parse_wheel_filename(path.name),
                    size=path.stat().st_size,
                    sha256=hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest(),
                ),
            )
            for path in paths
        )

        for path, wheel in wheels:
            assert path.is_file()
            assert not path.is_symlink()
            print("VERIFIED WHEEL:", wheel.filename, wheel.sha256)

        print("Originales Paketinventar: 16/16 OK")

        assert {
            (wheel.filename, wheel.sha256)
            for path, wheel in wheels
        } == {
            (item.filename, item.sha256)
            for item in preflight.inventory.wheels
        }

        original_hashes = {
            path: wheel.sha256
            for path, wheel in wheels
        }

        expected_commands = (
            preflight.bootstrap.command,
            dependencies.plan.installation_command,
            dependencies.plan.verification_command,
        )

        def verify_snapshot_hashes():

            for path, digest in original_hashes.items():

                assert hashlib.sha256(
                    path.read_bytes()
                ).hexdigest() == digest

        def verify_persistent_started():

            current = inspect_transaction(control)

            assert current.state == "execution_started"
            assert current.revision == 2

            assert (
                current.transaction_id
                == initial.transaction_id
            )

            assert current.preparation_only is True
            assert current.installation_authorized is False
            assert current.network_authorized is False
            assert current.execution_performed is False

            return current

        def isolated_test_authorization(candidate):

            # Test-only authorization. No production
            # authorization implementation is modified.

            assert candidate == preflight

            assert candidate.program_root == program

            assert program.resolve().is_relative_to(
                tmp_path.resolve()
            )

            assert integration.verify_live_preparation(
                preparation
            ) is preparation

            authorization_calls.append(candidate)
            pytest.fail("Unexpected legacy authorization.")

        def observed_real_process(
            candidate,
            *,
            phase,
            expected_backend_sha256,
            timeout,
            local_confirmed,
            local_runtime_result,
        ):
            assert candidate is preparation
            assert local_confirmed is True
            assert local_runtime_result is not None
            assert expected_backend_sha256 == (
                "523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6"
            )

            index = len(process_results)
            assert index < 3
            assert phase == (
                "offline_bootstrap",
                "offline_dependencies",
                "dependency_check",
            )[index]

            command = expected_commands[index]
            cwd = candidate.preflight.program_root

            if index == 0:
                env = dict(
                    candidate.preflight.bootstrap.bootstrap.execution_environment
                )
            else:
                env = dict(
                    candidate.dependency_session.plan.execution_environment
                )

            index = len(process_results)

            assert index < 3

            assert tuple(command) == tuple(
                expected_commands[index]
            )

            assert Path(cwd) == program

            assert Path(command[0]) == interpreter
            assert "-B" in command

            assert env.get("PIP_NO_INDEX") == "1"
            assert env.get("PIP_NO_CACHE_DIR") == "1"

            assert "ENSUREPIP_OPTIONS" not in env

            if index < 2:
                assert "--no-index" in command
                assert "--no-deps" in command

            if index == 1:
                assert "--require-hashes" in command

            before = verify_persistent_started()

            verify_snapshot_hashes()

            print()
            print(
                "REAL INSTALLER PROCESS:",
                index + 1,
            )

            print("COMMAND:", command)
            print("JOURNAL BEFORE:", before.state)

            # Invoke the original production process runner.
            # No simulated return code.

            result = real_phase(
                candidate,
                phase=phase,
                expected_backend_sha256=expected_backend_sha256,
                timeout=timeout,
                local_confirmed=local_confirmed,
                local_runtime_result=local_runtime_result,
            )

            print("RETURN CODE:", result.returncode)

            for field in ("stdout", "stderr"):

                output = getattr(result, field, None)

                if output:
                    print(field.upper() + ":", output)

            after = verify_persistent_started()

            assert after == before

            verify_snapshot_hashes()

            assert type(result.returncode) is int
            assert result.returncode == 0

            site_packages = preflight.bootstrap.targets.purelib

            assert not tuple(
                site_packages.rglob("__pycache__")
            )

            assert not tuple(
                site_packages.rglob("*.pyc")
            )

            print(
                "PASSED: No generated bytecode after process",
                index + 1,
            )

            process_results.append(result)

            print(
                "PASSED: Actual process completed:",
                index + 1,
            )

            print("JOURNAL AFTER:", after.state)

            return result

        def observed_real_postcheck(
            candidate,
            supplied_wheels,
        ):

            assert candidate == preflight

            assert len(process_results) == 3

            assert tuple(supplied_wheels) == wheels

            before = inspect_transaction(control)

            assert before.transaction_id == initial.transaction_id

            if not postcheck_results:
                assert before.state == "execution_started"
                assert before.revision == 2
            else:
                assert before.state == "execution_verified"
                assert before.revision == 3

            assert before.installation_authorized is False
            assert before.network_authorized is False

            verify_snapshot_hashes()

            print()
            print("========== REAL INSTALLATION POSTCHECK ==========")

            # Invoke the original independent postcheck.
            # No fabricated InstallationPostcheck object.

            result = real_postcheck(
                candidate,
                supplied_wheels,
            )

            assert isinstance(
                result,
                InstallationPostcheck,
            )

            assert result.program_root == program

            assert (
                result.environment_root
                == environment_root
            )

            assert (
                result.dependency_lock_sha256
                == preflight.dependency_lock_sha256
            )

            for field in (
                "package_inventory_verified",
                "unchanged_wheel_files_verified",
                "site_packages_paths_verified",
            ):
                assert getattr(result, field) is True
                print("VERIFIED:", field)

            for field in (
                "installation_complete",
                "startup_authorized",
                "production_authorized",
            ):
                assert getattr(result, field) is False

            assert inspect_transaction(control) == before

            verify_snapshot_hashes()

            postcheck_results.append(result)

            print("PASSED: Original independent postcheck completed.")

            return result

        with monkeypatch.context() as scoped:

            scoped.setattr(
                execution,
                "require_execution_authorization",
                isolated_test_authorization,
            )

            scoped.setattr(
                adapter,
                "execute_supervised_phase",
                observed_real_process,
            )

            scoped.setattr(
                execution,
                "verify_installation_postcheck",
                observed_real_postcheck,
            )

            result = execution.execute_verified_installation(
                preflight,
                bootstrap,
                dependencies,
                wheels,
                confirmed=True,
                local_backend_sha256="523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6",
                live_preparation=preparation,
            )

        assert (
            execution.require_execution_authorization
            is real_authorization
        )

        assert execution.run_installer_process is real_process
        assert adapter.execute_supervised_phase is real_phase
        assert not authorization_calls

        assert (
            execution.verify_installation_postcheck
            is real_postcheck
        )

        assert len(process_results) == 3
        assert len(postcheck_results) == 1

        assert postcheck_results[0].execution_verified is False
        assert result.postcheck.execution_verified is True

        assert result.postcheck == replace(
            postcheck_results[0],
            execution_verified=True,
        )

        print("PASSED: Expected execution verification transition.")
        print("PASSED: All remaining postcheck fields identical.")

        assert result.execution_performed is True

        for field in (
            "package_inventory_verified",
            "unchanged_wheel_files_verified",
            "site_packages_paths_verified",
        ):
            assert getattr(result.postcheck, field) is True

        assert result.postcheck.complete_inventory_verified is True
        assert len(result.postcheck.generated_script_records) == 6
        assert result.postcheck.expected_files
        assert result.postcheck.environment_path_inventory

        print("PASSED: Complete installed inventory verified.")
        assert result.installation_complete is False
        assert result.startup_authorized is False
        assert result.production_authorized is False

        assert execution.require_live_execution_result(
            preparation,
            result,
        ) is result

        verified = inspect_transaction(control)

        assert verified.state == "execution_verified"
        assert verified.revision == 3

        assert (
            verified.transaction_id
            == initial.transaction_id
        )

        assert verified.execution_performed is False
        assert verified.installation_authorized is False

        assert len(
            protected_controller_observations["captures"]
        ) == 1

        verify_snapshot_hashes()

        print("PASSED: Actual execution result registered.")
        print("PASSED: Persistent execution_verified revision 3.")
        print("PASSED: Original snapshot binding retained.")

        print(
            "Authorization checkpoints:",
            len(authorization_calls),
        )

        # Additional independent installed-package readback.

        readback = subprocess.run(
            [
                str(interpreter),
                "-I",
                "-B",
                "-c",
                (
                    "import importlib.metadata as m; "
                    "import pip, fastapi; "
                    "assert m.version('pip') == '25.1.1'; "
                    "assert m.version('fastapi') == '0.163.2'; "
                    "print('pip:', m.version('pip')); "
                    "print('fastapi:', m.version('fastapi')); "
                    "print('fastapi module:', fastapi.__file__)"
                ),
            ],
            cwd=program,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(tmp_path),
                "LANG": "C.UTF-8",
                "PYTHONNOUSERSITE": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PIP_NO_INDEX": "1",
            },
            capture_output=True,
            text=True,
            timeout=60,
        )

        print(readback.stdout)
        print(readback.stderr)

        assert readback.returncode == 0

        print("PASSED: Actual installed package imports verified.")

        major, minor = sys.version_info[:2]

        for name in (
            "pip",
            f"pip{major}",
            f"pip{major}.{minor}",
        ):
            script = environment_root / "bin" / name

            assert script.is_file()
            assert not script.is_symlink()
            assert os.access(script, os.X_OK)

            print("INSTALLED SCRIPT:", script.name)

        assert inspect_transaction(control) == verified

    # Until receipt binding exists, execution must not
    # silently become an authorized installation.

    assert len(final_postchecks) == 1

    assert final_postchecks[0] is result

    final = inspect_transaction(control)

    assert final.state == "recovery_required"
    assert final.revision == 4

    assert final.transaction_id == initial.transaction_id

    assert final.preparation_only is True
    assert final.installation_authorized is False
    assert final.network_authorized is False
    assert final.execution_performed is False

    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    assert not integration._LIVE_PREPARATIONS
    assert not integration._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    with runtime_instance_lock(
        runtime,
        create=False,
    ):
        pass

    print("PASSED: Persistent recovery_required revision 4.")
    print("PASSED: Private sessions removed.")
    print("PASSED: Live registries cleared.")
    print("PASSED: Runtime reservation released.")
    print("PASSED: Production authorization unchanged.")


@pytest.mark.parametrize(
    "tamper_kind",
    (
        "modified_file",
        "removed_file",
        "unexpected_file",
    ),
)
def test_actual_execution_finalization_tamper_protection(
    bundled_local_transaction_arguments,
    protected_controller_observations,
    monkeypatch,
    tmp_path,
    tamper_kind,
):
    import hashlib
    from dataclasses import replace
    import os
    import subprocess

    import installer.execution_integration as execution
    import installer.transaction_integration as integration

    from installer.installation_postcheck import (
        InstallationPostcheck,
    )

    from installer.wheel_storage import (
        VerifiedWheel,
        parse_wheel_filename,
    )

    from app.core.instance_lock import (
        runtime_instance_lock,
    )

    arguments = bundled_local_transaction_arguments

    control = arguments["transaction_control"]
    runtime = arguments["runtime_root"]
    program = arguments["program_root"]

    environment_root = program / ".venv"
    interpreter = environment_root / "bin/python"

    assert program.resolve().is_relative_to(
        tmp_path.resolve()
    )

    assert environment_root.resolve().is_relative_to(
        tmp_path.resolve()
    )

    assert control.resolve().is_relative_to(
        tmp_path.resolve()
    )

    assert runtime.resolve().is_relative_to(
        tmp_path.resolve()
    )

    real_authorization = (
        execution.require_execution_authorization
    )

    import installer.supervised_execution_adapter as adapter

    real_process = execution.run_installer_process
    real_phase = adapter.execute_supervised_phase

    real_postcheck = (
        execution.verify_installation_postcheck
    )

    process_results = []
    postcheck_results = []
    authorization_calls = []
    final_postchecks = []
    finalization_attempts = []
    finalization_errors = []
    tampered_paths = []

    real_final_verification = (
        execution._verify_completed_execution
    )

    def observe_final_verification(preparation):

        assert inspect_transaction(control).state == (
            "execution_verified"
        )

        assert len(process_results) == 3
        assert len(postcheck_results) == 1

        assert inspect_transaction(control).revision == 3

        assert integration.verify_live_preparation(
            preparation
        ) is preparation

        site_packages = (
            preparation.preflight.bootstrap.targets.purelib
        )

        victim = site_packages / "fastapi" / "__init__.py"

        assert victim.is_file()
        assert not victim.is_symlink()

        assert victim.resolve().is_relative_to(
            tmp_path.resolve()
        )

        original_content = victim.read_bytes()

        if tamper_kind == "modified_file":

            victim.write_bytes(
                original_content
                + bytes([10])
                + b"# finalization tamper fixture"
                + bytes([10])
            )

            assert victim.read_bytes() != original_content

            tampered_paths.append(victim)

        elif tamper_kind == "removed_file":

            victim.unlink()

            assert not victim.exists()

            tampered_paths.append(victim)

        elif tamper_kind == "unexpected_file":

            unexpected = (
                site_packages
                / "fastapi"
                / "unexpected_fixture.py"
            )

            assert not unexpected.exists()

            unexpected.write_bytes(
                b"# unexpected test fixture"
                + bytes([10])
            )

            tampered_paths.append(unexpected)

        else:
            raise AssertionError(tamper_kind)

        finalization_attempts.append(tamper_kind)

        print("INJECTED MANIPULATION:", tamper_kind)

        from installer.installation_postcheck import (
            InstallationPostcheckError,
        )

        from installer.installed_file_integrity import (
            InstalledFileError,
        )

        from installer.wheel_destinations import (
            WheelDestinationError,
        )

        try:

            result = real_final_verification(preparation)

        except (
            InstallationPostcheckError,
            InstalledFileError,
            WheelDestinationError,
        ) as error:

            message = str(error)

            if tamper_kind == "modified_file":

                assert type(error) is InstalledFileError

                assert "size mismatch" in message.lower()

                assert str(
                    victim.relative_to(environment_root)
                ) in message

            elif tamper_kind == "removed_file":

                assert type(error) is WheelDestinationError

                assert message == (
                    "Destination filesystem verification failed."
                )

                cause = error.__cause__

                assert type(cause) is FileNotFoundError

                assert cause.errno == 2

                assert cause.filename is not None

                assert Path(cause.filename) == victim

                assert not victim.exists()

                print(
                    "VERIFIED MISSING FILE:",
                    cause.filename,
                )

                print(
                    "VERIFIED ORIGINAL CAUSE:",
                    type(cause).__name__,
                )

            elif tamper_kind == "unexpected_file":

                assert type(error) is InstallationPostcheckError

                assert message == (
                    "Unexpected installed file: "
                    "fastapi/unexpected_fixture.py"
                )

            else:

                raise AssertionError(tamper_kind)

            finalization_errors.append(error)

            print(
                "EXPECTED POSTCHECK REJECTION:",
                type(error).__name__,
                str(error),
            )

            raise

        else:

            final_postchecks.append(result)

            raise AssertionError(
                "Manipulated installation accepted."
            )

    monkeypatch.setattr(
        execution,
        "_verify_completed_execution",
        observe_final_verification,
    )

    monkeypatch.delenv(
        "ENSUREPIP_OPTIONS",
        raising=False,
    )

    with pytest.raises(Exception) as rejected:
        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            initial = inspect_transaction(control)

            assert initial.state == "preflight_verified"
            assert initial.revision == 1

            assert initial == preparation.transaction

            preflight = preparation.preflight

            assert preflight.program_root == program

            assert preparation.installation_authorized is False
            assert preparation.network_authorized is False
            assert preparation.execution_performed is False

            bootstrap = preparation.bootstrap_session
            dependencies = preparation.dependency_session

            paths = (
                tuple(sorted(bootstrap.wheel_root.glob("*.whl")))
                + tuple(sorted(dependencies.wheel_root.glob("*.whl")))
            )

            assert len(paths) == 16
            assert len(preflight.inventory.wheels) == 16
            assert preflight.bootstrap_packages == ("pip",)
            assert len(preflight.dependency_packages) == 15

            wheels = tuple(
                (
                    path,
                    VerifiedWheel(
                        filename=path.name,
                        identity=parse_wheel_filename(path.name),
                        size=path.stat().st_size,
                        sha256=hashlib.sha256(
                            path.read_bytes()
                        ).hexdigest(),
                    ),
                )
                for path in paths
            )

            for path, wheel in wheels:
                assert path.is_file()
                assert not path.is_symlink()
                print("VERIFIED WHEEL:", wheel.filename, wheel.sha256)

            print("Originales Paketinventar: 15/15 OK")

            assert {
                (wheel.filename, wheel.sha256)
                for path, wheel in wheels
            } == {
                (item.filename, item.sha256)
                for item in preflight.inventory.wheels
            }

            original_hashes = {
                path: wheel.sha256
                for path, wheel in wheels
            }

            expected_commands = (
                preflight.bootstrap.command,
                dependencies.plan.installation_command,
                dependencies.plan.verification_command,
            )

            def verify_snapshot_hashes():

                for path, digest in original_hashes.items():

                    assert hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest() == digest

            def verify_persistent_started():

                current = inspect_transaction(control)

                assert current.state == "execution_started"
                assert current.revision == 2

                assert (
                    current.transaction_id
                    == initial.transaction_id
                )

                assert current.preparation_only is True
                assert current.installation_authorized is False
                assert current.network_authorized is False
                assert current.execution_performed is False

                return current

            def isolated_test_authorization(candidate):

                # Test-only authorization. No production
                # authorization implementation is modified.

                assert candidate == preflight

                assert candidate.program_root == program

                assert program.resolve().is_relative_to(
                    tmp_path.resolve()
                )

                assert integration.verify_live_preparation(
                    preparation
                ) is preparation

                authorization_calls.append(candidate)
                pytest.fail("Unexpected legacy authorization.")

            def observed_real_process(
                candidate,
                *,
                phase,
                expected_backend_sha256,
                timeout,
                local_confirmed,
                local_runtime_result,
            ):
                assert candidate is preparation
                assert local_confirmed is True
                assert local_runtime_result is not None
                assert expected_backend_sha256 == (
                    "523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6"
                )

                index = len(process_results)
                assert index < 3
                assert phase == (
                    "offline_bootstrap",
                    "offline_dependencies",
                    "dependency_check",
                )[index]

                command = expected_commands[index]
                cwd = candidate.preflight.program_root

                if index == 0:
                    env = dict(
                        candidate.preflight.bootstrap.bootstrap.execution_environment
                    )
                else:
                    env = dict(
                        candidate.dependency_session.plan.execution_environment
                    )

                index = len(process_results)

                assert index < 3

                assert tuple(command) == tuple(
                    expected_commands[index]
                )

                assert Path(cwd) == program

                assert Path(command[0]) == interpreter
                assert "-B" in command

                assert env.get("PIP_NO_INDEX") == "1"
                assert env.get("PIP_NO_CACHE_DIR") == "1"

                assert "ENSUREPIP_OPTIONS" not in env

                if index < 2:
                    assert "--no-index" in command
                    assert "--no-deps" in command

                if index == 1:
                    assert "--require-hashes" in command

                before = verify_persistent_started()

                verify_snapshot_hashes()

                print()
                print(
                    "REAL INSTALLER PROCESS:",
                    index + 1,
                )

                print("COMMAND:", command)
                print("JOURNAL BEFORE:", before.state)

                # Invoke the original production process runner.
                # No simulated return code.

                result = real_phase(
                    candidate,
                    phase=phase,
                    expected_backend_sha256=expected_backend_sha256,
                    timeout=timeout,
                    local_confirmed=local_confirmed,
                    local_runtime_result=local_runtime_result,
                )

                print("RETURN CODE:", result.returncode)

                for field in ("stdout", "stderr"):

                    output = getattr(result, field, None)

                    if output:
                        print(field.upper() + ":", output)

                after = verify_persistent_started()

                assert after == before

                verify_snapshot_hashes()

                assert type(result.returncode) is int
                assert result.returncode == 0

                site_packages = preflight.bootstrap.targets.purelib

                assert not tuple(
                    site_packages.rglob("__pycache__")
                )

                assert not tuple(
                    site_packages.rglob("*.pyc")
                )

                print(
                    "PASSED: No generated bytecode after process",
                    index + 1,
                )

                process_results.append(result)

                print(
                    "PASSED: Actual process completed:",
                    index + 1,
                )

                print("JOURNAL AFTER:", after.state)

                return result

            def observed_real_postcheck(
                candidate,
                supplied_wheels,
            ):

                assert candidate == preflight

                assert len(process_results) == 3

                assert tuple(supplied_wheels) == wheels

                before = verify_persistent_started()

                verify_snapshot_hashes()

                print()
                print("========== REAL INSTALLATION POSTCHECK ==========")

                # Invoke the original independent postcheck.
                # No fabricated InstallationPostcheck object.

                result = real_postcheck(
                    candidate,
                    supplied_wheels,
                )

                assert isinstance(
                    result,
                    InstallationPostcheck,
                )

                assert result.program_root == program

                assert (
                    result.environment_root
                    == environment_root
                )

                assert (
                    result.dependency_lock_sha256
                    == preflight.dependency_lock_sha256
                )

                for field in (
                    "package_inventory_verified",
                    "unchanged_wheel_files_verified",
                    "site_packages_paths_verified",
                ):
                    assert getattr(result, field) is True
                    print("VERIFIED:", field)

                for field in (
                    "installation_complete",
                    "startup_authorized",
                    "production_authorized",
                ):
                    assert getattr(result, field) is False

                assert verify_persistent_started() == before

                verify_snapshot_hashes()

                postcheck_results.append(result)

                print("PASSED: Original independent postcheck completed.")

                return result

            with monkeypatch.context() as scoped:

                scoped.setattr(
                    execution,
                    "require_execution_authorization",
                    isolated_test_authorization,
                )

                scoped.setattr(
                    adapter,
                    "execute_supervised_phase",
                    observed_real_process,
                )

                scoped.setattr(
                    execution,
                    "verify_installation_postcheck",
                    observed_real_postcheck,
                )

                result = execution.execute_verified_installation(
                    preflight,
                    bootstrap,
                    dependencies,
                    wheels,
                    confirmed=True,
                    local_backend_sha256="523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6",
                    live_preparation=preparation,
                )

            assert (
                execution.require_execution_authorization
                is real_authorization
            )

            assert execution.run_installer_process is real_process

            assert (
                execution.verify_installation_postcheck
                is real_postcheck
            )

            assert len(process_results) == 3
            assert len(postcheck_results) == 1

            assert postcheck_results[0].execution_verified is False
            assert result.postcheck.execution_verified is True

            assert result.postcheck == replace(
                postcheck_results[0],
                execution_verified=True,
            )

            assert result.postcheck.complete_inventory_verified is True
            assert len(result.postcheck.generated_script_records) == 6

            assert adapter.execute_supervised_phase is real_phase
            assert not authorization_calls

            print("PASSED: Expected execution verification transition.")
            print("PASSED: Complete installed inventory verified.")

            assert result.execution_performed is True
            assert result.installation_complete is False
            assert result.startup_authorized is False
            assert result.production_authorized is False

            assert execution.require_live_execution_result(
                preparation,
                result,
            ) is result

            verified = inspect_transaction(control)

            assert verified.state == "execution_verified"
            assert verified.revision == 3

            assert (
                verified.transaction_id
                == initial.transaction_id
            )

            assert verified.execution_performed is False
            assert verified.installation_authorized is False

            assert len(
                protected_controller_observations["captures"]
            ) == 1

            verify_snapshot_hashes()

            print("PASSED: Actual execution result registered.")
            print("PASSED: Persistent execution_verified revision 3.")
            print("PASSED: Original snapshot binding retained.")

            print(
                "Authorization checkpoints:",
                len(authorization_calls),
            )

            # Additional independent installed-package readback.

            readback = subprocess.run(
                [
                    str(interpreter),
                    "-I",
                    "-B",
                    "-c",
                    (
                        "import importlib.metadata as m; "
                        "import pip, fastapi; "
                        "assert m.version('pip') == '25.1.1'; "
                        "assert m.version('fastapi') == '0.163.2'; "
                        "print('pip:', m.version('pip')); "
                        "print('fastapi:', m.version('fastapi')); "
                        "print('fastapi module:', fastapi.__file__)"
                    ),
                ],
                cwd=program,
                env={
                    "PATH": "/usr/bin:/bin",
                    "HOME": str(tmp_path),
                    "LANG": "C.UTF-8",
                    "PYTHONNOUSERSITE": "1",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PIP_NO_INDEX": "1",
                },
                capture_output=True,
                text=True,
                timeout=60,
            )

            print(readback.stdout)
            print(readback.stderr)

            assert readback.returncode == 0

            print("PASSED: Actual installed package imports verified.")

            major, minor = sys.version_info[:2]

            for name in (
                "pip",
                f"pip{major}",
                f"pip{major}.{minor}",
            ):
                script = environment_root / "bin" / name

                assert script.is_file()
                assert not script.is_symlink()
                assert os.access(script, os.X_OK)

                print("INSTALLED SCRIPT:", script.name)

            assert inspect_transaction(control) == verified

    # Until receipt binding exists, execution must not
    # silently become an authorized installation.

    assert len(process_results) == 3
    assert len(postcheck_results) == 1

    diagnostic = rejected.value
    diagnostic_seen = set()

    while (
        diagnostic is not None
        and id(diagnostic) not in diagnostic_seen
    ):

        diagnostic_seen.add(id(diagnostic))

        print(
            "ACTUAL EXCEPTION:",
            type(diagnostic).__module__,
            type(diagnostic).__name__,
            str(diagnostic),
        )

        diagnostic = (
            diagnostic.__cause__
            or diagnostic.__context__
        )

    assert finalization_attempts == [tamper_kind]
    assert len(finalization_errors) == 1
    assert len(tampered_paths) == 1

    assert not final_postchecks

    # Require the precise original postcheck exception
    # in the controller's exception chain.

    current = rejected.value
    chain = []
    seen = set()

    while current is not None and id(current) not in seen:

        seen.add(id(current))
        chain.append(current)

        current = (
            current.__cause__
            or current.__context__
        )

    assert any(
        error is finalization_errors[0]
        for error in chain
    ), chain

    assert all(
        not isinstance(error, AssertionError)
        for error in chain
    ), chain

    print("PASSED: Original postcheck rejection propagated.")

    final = inspect_transaction(control)

    assert final.state == "recovery_required"
    assert final.revision == 4

    assert final.transaction_id == initial.transaction_id

    assert final.preparation_only is True
    assert final.installation_authorized is False
    assert final.network_authorized is False
    assert final.execution_performed is False

    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    assert not integration._LIVE_PREPARATIONS
    assert not integration._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    with runtime_instance_lock(
        runtime,
        create=False,
    ):
        pass

    print("PASSED: Persistent recovery_required revision 4.")
    print("PASSED: Private sessions removed.")
    print("PASSED: Live registries cleared.")
    print("PASSED: Runtime reservation released.")
    print("PASSED: Production authorization unchanged.")

    persisted = inspect_transaction(control)

    assert persisted == final

    journal_candidates = tuple(
        path for path in control.iterdir()
        if path.is_file()
        and not path.is_symlink()
    )

    journal_bytes = {
        path: path.read_bytes()
        for path in journal_candidates
    }

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    with pytest.raises(
        (
            InstallationTransactionError,
            SharedRuntimeReservationError,
        )
    ) as restart_rejected:

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ):
            pytest.fail(
                "Recovery-blocked transaction restarted."
            )

    restart_chain = []
    current = restart_rejected.value
    seen = set()

    while current is not None and id(current) not in seen:

        seen.add(id(current))
        restart_chain.append(current)

        current = (
            current.__cause__
            or current.__context__
        )

    assert any(
        isinstance(error, InstallationTransactionError)
        and "Interrupted transaction requires recovery"
            in str(error)
        for error in restart_chain
    ), restart_chain

    assert inspect_transaction(control) == persisted

    for path, content in journal_bytes.items():

        assert path.read_bytes() == content

    assert not integration._LIVE_PREPARATIONS
    assert not integration._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    with runtime_instance_lock(
        runtime,
        create=False,
    ):
        pass

    print("PASSED: Restart blocked by persistent recovery.")
    print("PASSED: Original journal bytes preserved.")
    print("PASSED: Manipulation rejected:", tamper_kind)


@pytest.fixture(autouse=True)
def observe_actual_generated_script_postchecks(
    request,
    monkeypatch,
):

    if request.node.name != 'test_actual_offline_controller_execution':
        yield
        return

    from installer import installation_postcheck

    from installer import wheel_entry_points

    original = (
        wheel_entry_points.verify_generated_script_permissions
    )

    original_inventory = (
        installation_postcheck._verify_preflight_generated_scripts
    )

    observed = []
    inventories = []

    def observe_script(root, interpreter, script):

        result = original(
            root,
            interpreter,
            script,
        )

        assert interpreter == root / "bin" / "python"

        assert script.destination == (
            root / "bin" / script.name
        )

        observed.append(
            (root, interpreter, script, result)
        )

        print(
            "LIVE SCRIPT VERIFIED:",
            script.name,
            result.size,
            result.sha256,
        )

        return result

    def observe_inventory(preflight):

        result = original_inventory(preflight)

        inventories.append(
            (preflight, result)
        )

        print(
            "LIVE SCRIPT INVENTORY VERIFIED:",
            len(result),
        )

        return result

    monkeypatch.setattr(
        wheel_entry_points,
        "verify_generated_script_permissions",
        observe_script,
    )

    monkeypatch.setattr(
        installation_postcheck,
        "_verify_preflight_generated_scripts",
        observe_inventory,
    )

    yield

    assert len(inventories) == 2

    first_preflight, first_records = inventories[0]
    final_preflight, final_records = inventories[1]

    assert type(first_preflight) is type(final_preflight)

    assert first_preflight == final_preflight, (
        "Initial and final preflight evidence differs."
    )

    assert first_preflight.program_root == (
        final_preflight.program_root
    )

    assert first_preflight.bootstrap == (
        final_preflight.bootstrap
    )

    assert first_preflight.bootstrap.targets == (
        final_preflight.bootstrap.targets
    )

    assert first_preflight.bootstrap.bootstrap.interpreter == (
        final_preflight.bootstrap.bootstrap.interpreter
    )

    assert first_preflight.inventory == (
        final_preflight.inventory
    )

    assert first_preflight.entry_points == (
        final_preflight.entry_points
    )

    assert first_preflight.entry_points.scripts == (
        final_preflight.entry_points.scripts
    )

    assert first_preflight.dependency_lock_sha256 == (
        final_preflight.dependency_lock_sha256
    )

    assert first_records == final_records

    print(
        "Same preflight Python object:",
        first_preflight is final_preflight,
    )

    print(
        "PASSED: Complete preflight value equality."
    )

    print(
        "PASSED: Bootstrap and interpreter path equality."
    )

    print(
        "PASSED: Wheel and script inventory equality."
    )

    print(
        "PASSED: Dependency lock binding equality."
    )

    assert len(first_records) == 6
    assert len(observed) == 12

    assert observed[:6] == observed[6:]

    names = {
        item[2].name
        for item in observed
    }

    assert names == {
        "fastapi",
        "idna",
        "pip",
        "pip3",
        f"pip{sys.version_info.major}.{sys.version_info.minor}",
        "uvicorn",
    }

    print("PASSED: Initial script postcheck verified.")
    print("PASSED: Final script postcheck verified.")
    print("PASSED: Original preflight evidence preserved.")
    print("PASSED: Both independent script inventories equal.")


@pytest.fixture
def generated_script_postcheck_evidence(tmp_path):

    from dataclasses import fields

    from installer.installation_preflight import (
        InstallationPreflight,
    )

    from installer.bootstrap_target import (
        BootstrapTargets,
        TargetedBootstrapPlan,
    )

    from installer.offline_bootstrap import (
        OfflineBootstrapPlan,
    )

    from installer.wheel_entry_points import (
        GeneratedScript,
        VerifiedEntryPointInventory,
        expected_generated_script_content,
    )

    from installer.installation_postcheck import (
        _verify_preflight_generated_scripts,
    )

    def construct(cls, **values):

        # Synthetic evidence for this isolated negative test.
        # Unused fields are not production verification evidence.

        from dataclasses import MISSING

        arguments = {}

        for field in fields(cls):

            if not field.init:
                continue

            if field.name in values:

                arguments[field.name] = values[field.name]

            elif (
                field.default is MISSING
                and field.default_factory is MISSING
            ):

                arguments[field.name] = None

        assert set(values).issubset(arguments)

        return cls(**arguments)

    program = tmp_path / "program"
    root = program / ".venv"
    scripts_root = root / "bin"

    scripts_root.mkdir(parents=True)

    root.chmod(0o700)
    scripts_root.chmod(0o700)

    interpreter = scripts_root / "python"

    version = (3, 14, 4)

    scripts = tuple(
        GeneratedScript(
            package="pip",
            name=name,
            reference="pip._internal.cli.main:main",
            destination=scripts_root / name,
        )
        for name in (
            "pip",
            "pip3",
            "pip3.14",
        )
    )

    actual_root = Path(
        "/tmp/pytest-of-chris/pytest-87/"
        "test_actual_offline_controller0/"
        "speedy_oscam_build/.venv"
    )

    actual_digest = (
        "86d0b412a0dd2eeb711bfb2dced6874fc7"
        "df07055ad3c4495867afb4288c39f4"
    )

    import hashlib

    for script in scripts:

        content = expected_generated_script_content(
            interpreter,
            script.reference,
        )

        actual_script = actual_root / "bin" / script.name

        if actual_script.is_file():

            actual_content = actual_script.read_bytes()

            assert hashlib.sha256(
                actual_content
            ).hexdigest() == actual_digest

            assert actual_content == (
                expected_generated_script_content(
                    actual_root / "bin" / "python",
                    script.reference,
                )
            )

        script.destination.write_bytes(content)
        script.destination.chmod(0o755)

    targets = construct(
        BootstrapTargets,
        environment_root=root,
        purelib=root / "lib/python3.14/site-packages",
        platlib=root / "lib/python3.14/site-packages",
        scripts=scripts_root,
        data=root,
        headers_root=root / "include",
        python_version=version,
    )

    bootstrap = construct(
        OfflineBootstrapPlan,
        program_root=program,
        interpreter=interpreter,
    )

    targeted = construct(
        TargetedBootstrapPlan,
        bootstrap=bootstrap,
        targets=targets,
    )

    inventory = VerifiedEntryPointInventory(
        entry_points=(),
        scripts=scripts,
    )

    preflight = construct(
        InstallationPreflight,
        program_root=program,
        bootstrap=targeted,
        entry_points=inventory,
        dependency_lock_sha256="a" * 64,
    )

    baseline = _verify_preflight_generated_scripts(
        preflight
    )

    assert len(baseline) == 3

    return preflight, baseline


@pytest.mark.parametrize(
    "tamper",
    [
        "content",
        "missing",
        "not_executable",
        "unsafe_permissions",
        "symlink",
        "hardlink",
        "directory",
        "fifo",
        "duplicate_destination",
        "empty_inventory",
        "mutable_inventory",
        "metadata_unverified",
        "destinations_unverified",
        "collisions_unverified",
        "foreign_interpreter",
        "foreign_environment",
        "foreign_scripts_root",
        "foreign_destination",
        "invalid_script_type",
        "invalid_inventory_type",
    ],
)
def test_generated_script_postcheck_rejects(
    generated_script_postcheck_evidence,
    tmp_path,
    tamper,
):

    from dataclasses import replace

    import os

    from installer.installation_postcheck import (
        InstallationPostcheckError,
        _verify_preflight_generated_scripts,
    )

    from installer.wheel_entry_points import (
        WheelEntryPointError,
    )

    preflight, baseline = (
        generated_script_postcheck_evidence
    )

    inventory = preflight.entry_points
    scripts = inventory.scripts
    script = scripts[0]

    destination = script.destination

    original_content = destination.read_bytes()

    if tamper == "content":

        content = bytearray(original_content)
        content[-1] ^= 1

        destination.write_bytes(content)

    elif tamper == "missing":

        destination.unlink()

    elif tamper == "not_executable":

        destination.chmod(0o644)

    elif tamper == "unsafe_permissions":

        destination.chmod(0o777)

    elif tamper == "symlink":

        other = tmp_path / "foreign-script"
        other.write_bytes(original_content)
        other.chmod(0o755)

        destination.unlink()
        destination.symlink_to(other)

    elif tamper == "hardlink":

        os.link(
            destination,
            tmp_path / "hardlink",
        )

    elif tamper == "directory":

        destination.unlink()
        destination.mkdir()

    elif tamper == "fifo":

        destination.unlink()
        os.mkfifo(destination)

    elif tamper == "duplicate_destination":

        inventory = replace(
            inventory,
            scripts=(*scripts, script),
        )

    elif tamper == "empty_inventory":

        inventory = replace(
            inventory,
            scripts=(),
        )

    elif tamper == "mutable_inventory":

        inventory = replace(
            inventory,
            scripts=list(scripts),
        )

    elif tamper == "metadata_unverified":

        inventory = replace(
            inventory,
            metadata_verified=False,
        )

    elif tamper == "destinations_unverified":

        inventory = replace(
            inventory,
            static_script_destinations_verified=False,
        )

    elif tamper == "collisions_unverified":

        inventory = replace(
            inventory,
            collisions_checked=False,
        )

    elif tamper == "foreign_interpreter":

        bootstrap = replace(
            preflight.bootstrap.bootstrap,
            interpreter=tmp_path / "foreign-python",
        )

        preflight = replace(
            preflight,
            bootstrap=replace(
                preflight.bootstrap,
                bootstrap=bootstrap,
            ),
        )

    elif tamper == "foreign_environment":

        targets = replace(
            preflight.bootstrap.targets,
            environment_root=tmp_path / "foreign-venv",
        )

        preflight = replace(
            preflight,
            bootstrap=replace(
                preflight.bootstrap,
                targets=targets,
            ),
        )

    elif tamper == "foreign_scripts_root":

        targets = replace(
            preflight.bootstrap.targets,
            scripts=tmp_path / "foreign-bin",
        )

        preflight = replace(
            preflight,
            bootstrap=replace(
                preflight.bootstrap,
                targets=targets,
            ),
        )

    elif tamper == "foreign_destination":

        inventory = replace(
            inventory,
            scripts=(
                replace(
                    script,
                    destination=tmp_path / "foreign-pip",
                ),
                *scripts[1:],
            ),
        )

    elif tamper == "invalid_script_type":

        inventory = replace(
            inventory,
            scripts=(object(), *scripts[1:]),
        )

    elif tamper == "invalid_inventory_type":

        inventory = object()

    else:

        pytest.fail("Unknown manipulation: " + tamper)

    preflight = replace(
        preflight,
        entry_points=inventory,
    )

    with pytest.raises(
        (
            InstallationPostcheckError,
            WheelEntryPointError,
        )
    ) as error:

        _verify_preflight_generated_scripts(
            preflight
        )

    print(
        "REJECTED:",
        tamper,
        type(error.value).__name__,
        str(error.value),
    )


def test_generated_script_postcheck_repeated_evidence(
    generated_script_postcheck_evidence,
):

    from installer.installation_postcheck import (
        _verify_preflight_generated_scripts,
    )

    preflight, baseline = (
        generated_script_postcheck_evidence
    )

    first = _verify_preflight_generated_scripts(
        preflight
    )

    final = _verify_preflight_generated_scripts(
        preflight
    )

    assert len(first) == 3
    assert first == baseline
    assert final == baseline

    assert preflight.installation_authorized is False
    assert preflight.execution_performed is False

    print("PASSED: Repeated script evidence identical.")


@pytest.mark.parametrize(
    "tamper",
    [
        "none",
        "missing_link",
        "foreign_link",
        "regular_file",
        "digest_changed",
        "digest_invalid",
        "digest_unverified",
        "foreign_program",
        "foreign_environment",
        "foreign_interpreter",
        "foreign_base",
        "version_changed",
        "measurement_failure",
        "link_changed_during_measurement",
    ],
)
def test_live_interpreter_integrity(
    actual_offline_transaction_arguments,
    protected_controller_runtime,
    monkeypatch,
    tmp_path,
    tamper,
):

    from dataclasses import replace

    from installer import bootstrap_security
    from installer import execution_integration

    arguments = dict(
        actual_offline_transaction_arguments
    )

    arguments["runtime_root"] = (
        protected_controller_runtime
    )

    arguments["operation"] = "install"

    with prepare_verified_transaction(
        **arguments
    ) as preparation:

        bootstrap = preparation.bootstrap_session
        environment = bootstrap.environment

        verify = (
            execution_integration
            ._verify_live_interpreter_integrity
        )

        error_type = (
            execution_integration
            .ExecutionIntegrationError
        )

        expected_digest = (
            environment.interpreter_sha256
        )

        assert verify(bootstrap) == expected_digest

        interpreter = environment.interpreter
        original_target = interpreter.readlink()

        original_measure = (
            bootstrap_security.measure_base_interpreter
        )

        assert interpreter.is_symlink()

        candidate = bootstrap

        try:

            with monkeypatch.context() as patch:

                if tamper == "none":

                    assert verify(bootstrap) == expected_digest
                    assert verify(bootstrap) == expected_digest

                    print(
                        "PASSED: Original interpreter verified."
                    )

                    return

                elif tamper == "missing_link":

                    interpreter.unlink()

                elif tamper == "foreign_link":

                    interpreter.unlink()
                    interpreter.symlink_to(
                        tmp_path / "foreign-python"
                    )

                elif tamper == "regular_file":

                    interpreter.unlink()
                    interpreter.write_bytes(
                        b"not an interpreter"
                    )
                    interpreter.chmod(0o700)

                elif tamper == "digest_changed":

                    changed_digest = (
                        "1" * 64
                        if expected_digest != "1" * 64
                        else "2" * 64
                    )

                    patch.setattr(
                        bootstrap_security,
                        "measure_base_interpreter",
                        lambda path: changed_digest,
                    )

                elif tamper == "digest_invalid":

                    candidate = replace(
                        bootstrap,
                        environment=replace(
                            environment,
                            interpreter_sha256="invalid",
                        ),
                    )

                elif tamper == "digest_unverified":

                    candidate = replace(
                        bootstrap,
                        environment=replace(
                            environment,
                            interpreter_integrity_measured=False,
                        ),
                    )

                elif tamper == "foreign_program":

                    candidate = replace(
                        bootstrap,
                        environment=replace(
                            environment,
                            program_root=tmp_path / "foreign",
                        ),
                    )

                elif tamper == "foreign_environment":

                    candidate = replace(
                        bootstrap,
                        environment=replace(
                            environment,
                            environment_root=tmp_path / "foreign",
                        ),
                    )

                elif tamper == "foreign_interpreter":

                    candidate = replace(
                        bootstrap,
                        environment=replace(
                            environment,
                            interpreter=tmp_path / "foreign",
                        ),
                    )

                elif tamper == "foreign_base":

                    candidate = replace(
                        bootstrap,
                        environment=replace(
                            environment,
                            base_python=tmp_path / "foreign",
                        ),
                    )

                elif tamper == "version_changed":

                    candidate = replace(
                        bootstrap,
                        environment=replace(
                            environment,
                            python_version=(3, 99, 0),
                        ),
                    )

                elif tamper == "measurement_failure":

                    def fail_measurement(path):

                        raise (
                            bootstrap_security
                            .BootstrapSecurityError(
                                "Injected measurement failure."
                            )
                        )

                    patch.setattr(
                        bootstrap_security,
                        "measure_base_interpreter",
                        fail_measurement,
                    )

                elif tamper == "link_changed_during_measurement":

                    def change_link(path):

                        result = original_measure(path)

                        interpreter.unlink()

                        interpreter.symlink_to(
                            tmp_path / "foreign-python"
                        )

                        return result

                    patch.setattr(
                        bootstrap_security,
                        "measure_base_interpreter",
                        change_link,
                    )

                else:

                    pytest.fail(
                        "Unknown interpreter manipulation."
                    )

                with pytest.raises(error_type) as error:

                    verify(candidate)

                print(
                    "REJECTED:",
                    tamper,
                    str(error.value),
                )

        finally:

            if (
                not interpreter.is_symlink()
                or interpreter.readlink() != original_target
            ):

                if (
                    interpreter.is_symlink()
                    or interpreter.exists()
                ):
                    interpreter.unlink()

                interpreter.symlink_to(original_target)

        assert verify(bootstrap) == expected_digest

        print("PASSED: Original interpreter restored.")


def test_protected_simulated_incomplete_evidence(
    bundled_local_transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
    monkeypatch,
):
    from types import SimpleNamespace
    from dataclasses import replace

    import subprocess
    import installer.execution_integration as execution

    from app.core.instance_lock import runtime_instance_lock

    original_validation = (
        execution._validate_execution_postcheck_binding
    )

    arguments = dict(bundled_local_transaction_arguments)
    runtime = protected_controller_runtime
    arguments["runtime_root"] = runtime

    control = arguments["transaction_control"]

    events = []
    processes = []
    authorization_calls = []
    postchecks = []
    registrations = []
    validation_calls = []

    original_live = (
        execution._require_live_execution_preparation
    )

    original_register = (
        execution._register_live_execution_result
    )

    def observe_live(*args, **kwargs):
        result = original_live(*args, **kwargs)

        assert result is preparation

        events.append("live")

        return result

    def simulated_authorization(candidate):
        assert candidate == preparation.preflight

        authorization_calls.append(candidate)

        events.append("authorization")

    def simulated_process(command, *, cwd, env, timeout):
        persistent = inspect_transaction(
            arguments["transaction_control"]
        )
        assert persistent.state == "execution_started"
        assert persistent.revision == 2
        assert persistent.transaction_id == preparation.transaction.transaction_id
        
        assert cwd == preparation.preflight.program_root
        assert env["PIP_NO_INDEX"] == "1"
        assert env["PIP_NO_CACHE_DIR"] == "1"

        assert not execution._LIVE_EXECUTION_RESULTS

        processes.append(command)

        events.append("process")

        return SimpleNamespace(returncode=0)

    def simulated_postcheck(candidate, wheels):
        import hashlib

        from installer.wheel_storage import (
            VerifiedWheel,
            parse_wheel_filename,
        )

        assert candidate == preparation.preflight
        assert len(processes) == 3

        persistent = inspect_transaction(control)

        assert (
            persistent.transaction_id
            == preparation.transaction.transaction_id
        )

        assert persistent.installation_authorized is False
        assert persistent.network_authorized is False

        if not postchecks:
            assert wheels == ()
            assert persistent.state == "execution_started"
            assert persistent.revision == 2
            assert not execution._LIVE_EXECUTION_RESULTS

            print(
                "PASSED: Initial simulated postcheck."
            )

        else:
            assert len(postchecks) == 1
            assert persistent.state == "execution_verified"
            assert persistent.revision == 3

            assert len(registrations) == 1

            registered = execution._LIVE_EXECUTION_RESULTS.get(
                id(preparation)
            )

            assert registered is not None
            assert registered[0] is preparation
            assert registered[1] is registrations[0]

            assert registered[1].postcheck is postchecks[0]

            expected_paths = (
                preparation.bootstrap_session.wheel_root
                / "pip-1.0-py3-none-any.whl",
                preparation.dependency_session.wheel_root
                / "example-1.0-py3-none-any.whl",
            )

            assert type(wheels) is tuple
            assert len(wheels) == 2

            assert tuple(
                path for path, wheel in wheels
            ) == expected_paths

            expected_inventory = {
                (item.filename, item.sha256)
                for item in candidate.inventory.wheels
            }

            actual_inventory = {
                (wheel.filename, wheel.sha256)
                for path, wheel in wheels
            }

            assert len(expected_inventory) == 2
            assert actual_inventory == expected_inventory

            for path, wheel in wheels:
                assert type(wheel) is VerifiedWheel
                assert path.is_file()
                assert not path.is_symlink()

                assert wheel.filename == path.name
                assert wheel.size == path.stat().st_size

                assert wheel.identity == parse_wheel_filename(
                    path.name
                )

                assert wheel.sha256 == hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()

                print(
                    "VERIFIED FINAL WHEEL:",
                    wheel.filename,
                    wheel.size,
                    wheel.sha256,
                )

            print(
                "PASSED: Final postcheck wheel binding."
            )

        from installer.installed_packages import (
            compare_installed_packages,
        )
        from installer.installed_file_integrity import (
            InstalledFileVerification,
        )

        result = execution.InstallationPostcheck(
            program_root=candidate.program_root,
            environment_root=candidate.program_root / ".venv",
            dependency_lock_sha256=candidate.dependency_lock_sha256,
            packages=compare_installed_packages(
                (("pip", "1.0"), ("example", "1.0")),
                (("pip", "1.0"), ("example", "1.0")),
            ),
            files=InstalledFileVerification(
                verified_files=1,
                verified_bytes=10,
            ),
        )

        if postchecks:
            assert result == postchecks[0]
            assert result is not postchecks[0]

            print(
                "PASSED: Independent postcheck result matches."
            )

        postchecks.append(result)

        events.append("postcheck")

        return result

    def simulated_validation(result, candidate, root):
        assert type(result) is execution.ExecutionIntegrationResult

        assert candidate == preparation.preflight
        assert result.program_root == root
        assert result.postcheck is postchecks[0]

        assert result.completed_phases == (
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
            "installation_postcheck",
        )

        assert result.execution_performed is True
        assert result.installation_complete is False
        assert result.startup_authorized is False
        assert result.production_authorized is False

        original_validation(result, candidate, root)

        print("PASSED: Original result validation.")

        validation_calls.append(result)

        events.append("validation")

    def observe_registration(candidate, result):
        assert candidate is preparation

        assert len(authorization_calls) == 11
        assert len(processes) == 3
        assert len(postchecks) == 1

        assert not execution._LIVE_EXECUTION_RESULTS

        original_register(candidate, result)

        registrations.append(result)

        events.append("registration")

    def forbidden_process(*args, **kwargs):
        pytest.fail("Unexpected real subprocess execution.")

    monkeypatch.setattr(
        execution,
        "_require_live_execution_preparation",
        observe_live,
    )

    monkeypatch.setattr(
        execution,
        "require_execution_authorization",
        simulated_authorization,
    )


    import installer.supervised_execution_adapter as supervisor_adapter

    def simulated_supervised_phase(
        candidate,
        *,
        phase,
        expected_backend_sha256,
        timeout=300,
        local_confirmed=False,
        local_runtime_result=None,
    ):
        assert candidate is preparation
        assert local_confirmed is True
        assert local_runtime_result is not None
        assert expected_backend_sha256 == (
            "523da3e7399044be5163aee6f57a77a6"
            "bef7454376e28f0a0627920bae1b76b6"
        )

        bootstrap = candidate.preflight.bootstrap
        plan = candidate.dependency_session.plan

        phase_commands = {
            "offline_bootstrap": (
                bootstrap.command,
                dict(bootstrap.bootstrap.execution_environment),
            ),
            "offline_dependencies": (
                plan.installation_command,
                dict(plan.execution_environment),
            ),
            "dependency_check": (
                plan.verification_command,
                dict(plan.execution_environment),
            ),
        }

        assert phase in phase_commands
        command, environment = phase_commands[phase]

        return simulated_process(
            command,
            cwd=candidate.preflight.program_root,
            env=environment,
            timeout=timeout,
        )

    monkeypatch.setattr(
        supervisor_adapter,
        "execute_supervised_phase",
        simulated_supervised_phase,
    )

    monkeypatch.setattr(
        execution,
        "verify_installation_postcheck",
        simulated_postcheck,
    )

    monkeypatch.setattr(
        execution,
        "_validate_execution_postcheck_binding",
        simulated_validation,
    )

    monkeypatch.setattr(
        execution,
        "_register_live_execution_result",
        observe_registration,
    )


    import installer.process_supervisor_execution as diagnostic_supervisor

    original_diagnostic_supervisor = (
        diagnostic_supervisor.run_supervised_installer_process
    )
    original_diagnostic_popen = subprocess.Popen

    def run_real_diagnostic(candidate, **kwargs):
        assert candidate is preparation
        assert kwargs.get("phase") == "runtime_scheme_probe"
        assert kwargs.get("extended_diagnostics") is True
        assert kwargs.get("expected_backend_sha256") == (
            "523da3e7399044be5163aee6f57a77a6b"
            "ef7454376e28f0a0627920bae1b76b6"
        )

        assert subprocess.Popen is forbidden_process

        with monkeypatch.context() as diagnostic_patch:
            diagnostic_patch.setattr(
                subprocess,
                "Popen",
                original_diagnostic_popen,
            )

            result = original_diagnostic_supervisor(
                candidate,
                **kwargs,
            )

        assert subprocess.Popen is forbidden_process
        assert type(result.returncode) is int
        assert result.returncode == 0
        assert result.runtime_scheme_evidence is not None
        assert result.isolation_observations is not None

        print("Echte Laufzeitdiagnose abgeschlossen: OK")
        print("Subprozesssperre wiederhergestellt: OK")

        return result

    monkeypatch.setattr(
        diagnostic_supervisor,
        "run_supervised_installer_process",
        run_real_diagnostic,
    )

    monkeypatch.setattr(
        subprocess,
        "Popen",
        forbidden_process,
    )

    assert not execution._LIVE_EXECUTION_RESULTS

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )

    with pytest.raises(
        SharedRuntimeReservationError,
        match="^Shared runtime reservation unavailable[.]$",
    ) as completion_error:
        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            state = inspect_transaction(control)

            assert state.state == "preflight_verified"

            def execute():
                return execution.execute_verified_installation(
                    preparation.preflight,
                    preparation.bootstrap_session,
                    preparation.dependency_session,
                    (),
                    confirmed=True,
                    live_preparation=preparation,
                    local_backend_sha256="523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6",
                )

            with pytest.raises(
                execution.ExecutionIntegrationError,
                match="^Incomplete execution evidence: complete_inventory_verified$",
            ):
                execute()

            assert len(processes) == 3
            assert len(postchecks) == 1
            assert postchecks[0].complete_inventory_verified is False
            assert postchecks[0].execution_verified is False
            assert postchecks[0].installation_complete is False
            assert postchecks[0].startup_authorized is False
            assert postchecks[0].production_authorized is False
            assert not registrations
            assert not validation_calls
            assert not authorization_calls
            assert not execution._LIVE_EXECUTION_RESULTS

            with pytest.raises(execution.ExecutionIntegrationError):
                execute()

            assert len(processes) == 3
            assert len(postchecks) == 1
            assert not execution._LIVE_EXECUTION_RESULTS

            bootstrap_root = preparation.bootstrap_session.root
            dependency_root = preparation.dependency_session.root
            transaction_id = preparation.transaction.transaction_id

    cause = completion_error.value.__cause__

    assert type(cause) is execution.ExecutionIntegrationError
    assert str(cause) == (
        "Incomplete execution attempt prevents completion."
    )

    print("Incomplete transaction completion rejected: OK")
    print("Exact original exception verified: OK")

    persistent = inspect_transaction(control)

    assert persistent.state == "recovery_required"
    assert persistent.revision == 3
    assert persistent.transaction_id == transaction_id
    assert persistent.installation_authorized is False
    assert persistent.network_authorized is False
    assert persistent.execution_performed is False

    assert not bootstrap_root.exists()
    assert not dependency_root.exists()
    assert not execution._LIVE_EXECUTION_RESULTS
    assert not execution._LIVE_EXECUTION_ATTEMPTS

    with runtime_instance_lock(runtime, create=False):
        pass

    print("Incomplete evidence rejected: OK")
    print("Repeated execution rejected: OK")
    print("Persistent recovery state: OK")
    print("Private sessions removed: OK")
    print("Runtime reservation released: OK")
    print("No production authorization: OK")




@pytest.mark.parametrize("phase", (0, 1, 2))
@pytest.mark.parametrize(
    "failure_mode",
    ("nonzero", "exception", "invalid_returncode"),
)
def test_protected_simulated_process_failure(
    bundled_local_transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
    monkeypatch,
    phase,
    failure_mode,
):
    from types import SimpleNamespace
    import subprocess

    import installer.execution_integration as execution
    import installer.transaction_integration as transaction

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )
    from app.core.instance_lock import runtime_instance_lock

    arguments = dict(bundled_local_transaction_arguments)
    runtime = protected_controller_runtime
    arguments["runtime_root"] = runtime

    control = arguments["transaction_control"]

    calls = []
    authorization_calls = []
    postcheck_calls = []
    live_checks = []

    phases = (
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    )

    original_live = (
        execution._require_live_execution_preparation
    )

    class SimulatedProcessError(RuntimeError):
        pass

    def observe_live(*args, **kwargs):
        actual = original_live(*args, **kwargs)

        assert actual is preparation

        live_checks.append(actual)

        return actual

    def authorize(candidate):
        assert candidate == preparation.preflight

        authorization_calls.append(candidate)

    def runner(command, *, cwd, env, timeout):
        index = len(calls)

        assert index <= phase
        assert command == commands[index]
        assert cwd == preparation.preflight.program_root
        assert env == environments[index]
        assert timeout == 300

        assert env["PIP_NO_INDEX"] == "1"
        assert env["PIP_NO_CACHE_DIR"] == "1"

        persistent = inspect_transaction(control)

        assert persistent.state == "execution_started"
        assert persistent.revision == 2
        assert persistent.transaction_id == initial.transaction_id
        assert persistent.installation_authorized is False
        assert persistent.network_authorized is False

        assert not execution._LIVE_EXECUTION_RESULTS

        calls.append(command)

        print(
            "SIMULATED PROCESS:",
            index,
            phases[index],
        )

        if index != phase:
            return SimpleNamespace(returncode=0)

        if failure_mode == "exception":
            raise SimulatedProcessError(
                "Simulated process exception"
            )

        if failure_mode == "nonzero":
            return SimpleNamespace(returncode=1)

        assert failure_mode == "invalid_returncode"

        return SimpleNamespace(returncode=False)

    def forbidden_postcheck(*args, **kwargs):
        postcheck_calls.append(args)

        pytest.fail(
            "Postcheck must not follow a failed process."
        )

    def forbidden_process(*args, **kwargs):
        pytest.fail(
            "Unexpected real subprocess execution."
        )

    monkeypatch.setattr(
        execution,
        "_require_live_execution_preparation",
        observe_live,
    )

    monkeypatch.setattr(
        execution,
        "require_execution_authorization",
        authorize,
    )


    import installer.supervised_execution_adapter as supervisor_adapter

    def simulated_supervised_phase(
        candidate,
        *,
        phase,
        expected_backend_sha256,
        timeout=300,
        local_confirmed=False,
        local_runtime_result=None,
    ):
        assert candidate is preparation
        assert local_confirmed is True
        assert local_runtime_result is not None
        assert expected_backend_sha256 == (
            "523da3e7399044be5163aee6f57a77a6"
            "bef7454376e28f0a0627920bae1b76b6"
        )

        bootstrap = candidate.preflight.bootstrap
        plan = candidate.dependency_session.plan

        phase_commands = {
            "offline_bootstrap": (
                bootstrap.command,
                dict(bootstrap.bootstrap.execution_environment),
            ),
            "offline_dependencies": (
                plan.installation_command,
                dict(plan.execution_environment),
            ),
            "dependency_check": (
                plan.verification_command,
                dict(plan.execution_environment),
            ),
        }

        assert phase in phase_commands
        command, environment = phase_commands[phase]

        return runner(
            command,
            cwd=candidate.preflight.program_root,
            env=environment,
            timeout=timeout,
        )

    monkeypatch.setattr(
        supervisor_adapter,
        "execute_supervised_phase",
        simulated_supervised_phase,
    )

    monkeypatch.setattr(
        execution,
        "verify_installation_postcheck",
        forbidden_postcheck,
    )


    import installer.process_supervisor_execution as diagnostic_supervisor

    original_diagnostic_supervisor = (
        diagnostic_supervisor.run_supervised_installer_process
    )
    original_diagnostic_popen = subprocess.Popen

    def run_real_diagnostic(candidate, **kwargs):
        assert candidate is preparation
        assert kwargs.get("phase") == "runtime_scheme_probe"
        assert kwargs.get("extended_diagnostics") is True
        assert kwargs.get("expected_backend_sha256") == (
            "523da3e7399044be5163aee6f57a77a6b"
            "ef7454376e28f0a0627920bae1b76b6"
        )

        assert subprocess.Popen is forbidden_process

        with monkeypatch.context() as diagnostic_patch:
            diagnostic_patch.setattr(
                subprocess,
                "Popen",
                original_diagnostic_popen,
            )

            result = original_diagnostic_supervisor(
                candidate,
                **kwargs,
            )

        assert subprocess.Popen is forbidden_process
        assert type(result.returncode) is int
        assert result.returncode == 0
        assert result.runtime_scheme_evidence is not None
        assert result.isolation_observations is not None

        print("Echte Laufzeitdiagnose abgeschlossen: OK")
        print("Subprozesssperre wiederhergestellt: OK")

        return result

    monkeypatch.setattr(
        diagnostic_supervisor,
        "run_supervised_installer_process",
        run_real_diagnostic,
    )

    monkeypatch.setattr(
        subprocess,
        "Popen",
        forbidden_process,
    )

    assert not transaction._LIVE_PREPARATIONS
    assert not execution._LIVE_EXECUTION_RESULTS
    assert not execution._LIVE_EXECUTION_ATTEMPTS

    if failure_mode == "exception":
        expected_type = SimulatedProcessError
        expected_message = "Simulated process exception"
    else:
        expected_type = execution.ExecutionIntegrationError
        expected_message = (
            "Installation process failed: " + phases[phase]
        )

    with pytest.raises(
        (expected_type, SharedRuntimeReservationError)
    ) as failure:

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            initial = inspect_transaction(control)

            assert initial.state == "preflight_verified"
            assert initial.revision == 1

            bootstrap = preparation.preflight.bootstrap
            plan = preparation.dependency_session.plan

            commands = (
                bootstrap.command,
                plan.installation_command,
                plan.verification_command,
            )

            environments = (
                dict(bootstrap.bootstrap.execution_environment),
                dict(plan.execution_environment),
                dict(plan.execution_environment),
            )

            execution.execute_verified_installation(
                preparation.preflight,
                preparation.bootstrap_session,
                preparation.dependency_session,
                (),
                confirmed=True,
                live_preparation=preparation,
                local_backend_sha256="523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6",
            )

            pytest.fail(
                "Execution continued after a process failure."
            )

    causes = []
    cause = failure.value

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        type(item) is expected_type
        and str(item) == expected_message
        for item in causes
    ), causes

    assert len(calls) == phase + 1
    assert tuple(calls) == commands[:phase + 1]

    assert not postcheck_calls

    expected_checkpoints = 21 + 10 * phase

    assert len(live_checks) == expected_checkpoints
    assert len(authorization_calls) == 0

    assert all(
        item is preparation
        for item in live_checks
    )

    assert len(
        protected_controller_observations["captures"]
    ) == 1

    recovered = inspect_transaction(control)

    assert recovered.state == "recovery_required"
    assert recovered.revision == 3
    assert recovered.transaction_id == initial.transaction_id

    assert recovered.preparation_only is True
    assert recovered.execution_performed is False
    assert recovered.installation_authorized is False
    assert recovered.network_authorized is False

    assert not transaction._LIVE_PREPARATIONS
    assert not transaction._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_RESULTS
    assert not execution._LIVE_EXECUTION_ATTEMPTS

    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    with pytest.raises(
        transaction.TransactionIntegrationError
    ):
        transaction.verify_live_preparation(preparation)

    with runtime_instance_lock(runtime, create=False):
        pass

    print("PASSED: Exact process failure:", expected_message)
    print("PASSED: Process count:", len(calls))
    print("PASSED: Authorization checkpoints:", expected_checkpoints)
    print("PASSED: No subsequent installation process.")
    print("PASSED: No installation postcheck.")
    print("PASSED: Persistent recovery state, revision 3.")
    print("PASSED: Registries and private sessions cleared.")
    print("PASSED: Runtime reservation released.")



@pytest.mark.parametrize(
    "damage",
    (
        "exception",
        "package_inventory_verified",
        "unchanged_wheel_files_verified",
        "site_packages_paths_verified",
        "dependency_lock_sha256",
        "zero_digest",
        "uppercase_digest",
        "empty_digest",
        "missing_digest",
        "program_root",
    ),
)
def test_protected_simulated_postcheck_failure(
    bundled_local_transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
    monkeypatch,
    damage,
):
    from types import SimpleNamespace
    from dataclasses import replace
    import subprocess

    import installer.execution_integration as execution
    import installer.transaction_integration as transaction

    from installer.installed_packages import (
        compare_installed_packages,
    )
    from installer.installed_file_integrity import (
        InstalledFileVerification,
    )
    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )
    from app.core.instance_lock import runtime_instance_lock

    arguments = dict(bundled_local_transaction_arguments)
    runtime = protected_controller_runtime
    arguments["runtime_root"] = runtime

    control = arguments["transaction_control"]

    calls = []
    authorizations = []
    live_checks = []
    postchecks = []

    original_live = (
        execution._require_live_execution_preparation
    )

    original_validation = (
        execution._validate_execution_postcheck_binding
    )

    class SimulatedPostcheckError(RuntimeError):
        pass

    def observe_live(*args, **kwargs):
        actual = original_live(*args, **kwargs)
        assert actual is preparation
        live_checks.append(actual)
        return actual

    def authorize(candidate):
        assert candidate == preparation.preflight
        authorizations.append(candidate)

    def runner(command, *, cwd, env, timeout):
        index = len(calls)

        assert index < 3
        assert command == commands[index]
        assert cwd == preparation.preflight.program_root
        assert env == environments[index]
        assert timeout == 300

        assert env["PIP_NO_INDEX"] == "1"
        assert env["PIP_NO_CACHE_DIR"] == "1"

        persistent = inspect_transaction(control)

        assert persistent.state == "execution_started"
        assert persistent.revision == 2
        assert persistent.transaction_id == initial.transaction_id

        assert not persistent.installation_authorized
        assert not persistent.network_authorized
        assert not execution._LIVE_EXECUTION_RESULTS

        calls.append(command)

        print("SIMULATED PROCESS:", index)

        return SimpleNamespace(returncode=0)

    def verify(candidate, wheels):
        assert candidate == preparation.preflight
        assert wheels == ()
        assert len(calls) == 3
        assert not postchecks

        persistent = inspect_transaction(control)

        assert persistent.state == "execution_started"
        assert persistent.revision == 2
        assert persistent.transaction_id == initial.transaction_id

        assert not execution._LIVE_EXECUTION_RESULTS

        postchecks.append(candidate)

        if damage == "exception":
            raise SimulatedPostcheckError(
                "Simulated postcheck failure"
            )

        baseline = execution.InstallationPostcheck(
            program_root=candidate.program_root,
            environment_root=candidate.program_root / ".venv",
            dependency_lock_sha256=(
                candidate.dependency_lock_sha256
            ),
            packages=compare_installed_packages(
                (("pip", "1.0"), ("example", "1.0")),
                (("pip", "1.0"), ("example", "1.0")),
            ),
            files=InstalledFileVerification(
                verified_files=1,
                verified_bytes=10,
            ),
        )

        assert baseline.package_inventory_verified is True
        assert baseline.unchanged_wheel_files_verified is True
        assert baseline.site_packages_paths_verified is True

        digest_damage = {
            "dependency_lock_sha256": "f" * 64,
            "zero_digest": "0" * 64,
            "uppercase_digest": "A" * 64,
            "empty_digest": "",
            "missing_digest": None,
        }

        field = damage

        if damage in digest_damage:
            field = "dependency_lock_sha256"
            value = digest_damage[damage]
            assert value != baseline.dependency_lock_sha256

        elif damage == "program_root":
            value = candidate.program_root / "unexpected"

        else:
            value = False

        damaged = replace(
            baseline,
            **{field: value},
        )

        assert getattr(damaged, field) == value
        assert damaged != baseline

        print("SIMULATED POSTCHECK DAMAGE:", damage)

        return damaged

    def forbidden_registration(*args, **kwargs):
        pytest.fail("Result registration after failed postcheck.")

    def forbidden_process(*args, **kwargs):
        pytest.fail("Unexpected real subprocess execution.")

    monkeypatch.setattr(
        execution,
        "_require_live_execution_preparation",
        observe_live,
    )
    monkeypatch.setattr(
        execution,
        "require_execution_authorization",
        authorize,
    )
    import installer.supervised_execution_adapter as supervisor_adapter

    def simulated_supervised_phase(
        candidate,
        *,
        phase,
        expected_backend_sha256,
        timeout=300,
        local_confirmed=False,
        local_runtime_result=None,
    ):
        assert candidate is preparation
        assert local_confirmed is True
        assert local_runtime_result is not None
        assert expected_backend_sha256 == (
            "523da3e7399044be5163aee6f57a77a6"
            "bef7454376e28f0a0627920bae1b76b6"
        )

        bootstrap = candidate.preflight.bootstrap
        plan = candidate.dependency_session.plan

        phase_commands = {
            "offline_bootstrap": (
                bootstrap.command,
                dict(bootstrap.bootstrap.execution_environment),
            ),
            "offline_dependencies": (
                plan.installation_command,
                dict(plan.execution_environment),
            ),
            "dependency_check": (
                plan.verification_command,
                dict(plan.execution_environment),
            ),
        }

        assert phase in phase_commands
        command, environment = phase_commands[phase]

        return runner(
            command,
            cwd=candidate.preflight.program_root,
            env=environment,
            timeout=timeout,
        )

    monkeypatch.setattr(
        supervisor_adapter,
        "execute_supervised_phase",
        simulated_supervised_phase,
    )

    monkeypatch.setattr(
        execution,
        "verify_installation_postcheck",
        verify,
    )
    import installer.process_supervisor_execution as diagnostic_supervisor

    original_diagnostic_supervisor = (
        diagnostic_supervisor.run_supervised_installer_process
    )
    original_diagnostic_popen = subprocess.Popen

    def run_real_diagnostic(candidate, **kwargs):
        assert candidate is preparation
        assert kwargs.get("phase") == "runtime_scheme_probe"
        assert kwargs.get("extended_diagnostics") is True
        assert kwargs.get("expected_backend_sha256") == (
            "523da3e7399044be5163aee6f57a77a6b"
            "ef7454376e28f0a0627920bae1b76b6"
        )

        assert subprocess.Popen is forbidden_process

        with monkeypatch.context() as diagnostic_patch:
            diagnostic_patch.setattr(
                subprocess,
                "Popen",
                original_diagnostic_popen,
            )

            result = original_diagnostic_supervisor(
                candidate,
                **kwargs,
            )

        assert subprocess.Popen is forbidden_process
        assert type(result.returncode) is int
        assert result.returncode == 0
        assert result.runtime_scheme_evidence is not None
        assert result.isolation_observations is not None

        print("Echte Laufzeitdiagnose abgeschlossen: OK")
        print("Subprozesssperre wiederhergestellt: OK")

        return result

    monkeypatch.setattr(
        diagnostic_supervisor,
        "run_supervised_installer_process",
        run_real_diagnostic,
    )

    monkeypatch.setattr(
        subprocess,
        "Popen",
        forbidden_process,
    )


    monkeypatch.setattr(
        execution,
        "_register_live_execution_result",
        forbidden_registration,
    )

    assert (
        execution._validate_execution_postcheck_binding
        is original_validation
    )

    assert not transaction._LIVE_PREPARATIONS
    assert not execution._LIVE_EXECUTION_RESULTS
    assert not execution._LIVE_EXECUTION_ATTEMPTS

    if damage == "exception":
        expected_type = SimulatedPostcheckError
        expected_message = "Simulated postcheck failure"

    else:
        expected_type = execution.ExecutionIntegrationError

        expected_message = "Installation postcheck failed."

    with pytest.raises(
        (expected_type, SharedRuntimeReservationError)
    ) as failure:

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            initial = inspect_transaction(control)

            assert initial.state == "preflight_verified"
            assert initial.revision == 1

            bootstrap = preparation.preflight.bootstrap
            plan = preparation.dependency_session.plan

            commands = (
                bootstrap.command,
                plan.installation_command,
                plan.verification_command,
            )

            environments = (
                dict(bootstrap.bootstrap.execution_environment),
                dict(plan.execution_environment),
                dict(plan.execution_environment),
            )

            execution.execute_verified_installation(
                preparation.preflight,
                preparation.bootstrap_session,
                preparation.dependency_session,
                (),
                confirmed=True,
                local_backend_sha256="523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6",
                live_preparation=preparation,
            )

            pytest.fail(
                "Execution accepted a failed postcheck."
            )

    causes = []
    cause = failure.value

    while cause is not None:
        causes.append(cause)
        print("EXCEPTION:", type(cause).__name__, str(cause))
        cause = cause.__cause__

    assert any(
        type(item) is expected_type
        and str(item) == expected_message
        for item in causes
    ), causes

    assert tuple(calls) == commands
    assert len(postchecks) == 1

    print('Live-Checkpoints:', len(live_checks))
    assert len(live_checks) == 51
    assert len(authorizations) == 0

    assert all(
        item is preparation
        for item in live_checks
    )

    assert len(
        protected_controller_observations["captures"]
    ) == 1

    recovered = inspect_transaction(control)

    assert recovered.state == "recovery_required"
    assert recovered.revision == 3
    assert recovered.transaction_id == initial.transaction_id

    assert recovered.preparation_only is True
    assert recovered.execution_performed is False
    assert recovered.installation_authorized is False
    assert recovered.network_authorized is False

    assert not transaction._LIVE_PREPARATIONS
    assert not transaction._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_RESULTS
    assert not execution._LIVE_EXECUTION_ATTEMPTS

    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    with pytest.raises(
        transaction.TransactionIntegrationError
    ):
        transaction.verify_live_preparation(preparation)

    with runtime_instance_lock(runtime, create=False):
        pass

    print("PASSED: Exact postcheck rejection:", expected_message)
    print("PASSED: Three simulated processes completed.")
    print("PASSED: Exactly one postcheck.")
    print("PASSED: 51 live checkpoints.")
    print("PASSED: No production authorization.")
    print("PASSED: Original result validation preserved.")
    print("PASSED: Persistent recovery state, revision 3.")
    print("PASSED: Registries and private sessions cleared.")
    print("PASSED: Runtime reservation released.")



@pytest.mark.parametrize(
    "binding",
    ("preflight", "bootstrap_session", "dependency_session"),
)
def test_protected_original_preparation_binding(
    transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
    monkeypatch,
    binding,
):
    from dataclasses import replace

    import installer.execution_integration as execution
    import installer.transaction_integration as transaction

    from app.core.instance_lock import runtime_instance_lock

    arguments = dict(transaction_arguments)
    runtime = protected_controller_runtime
    arguments["runtime_root"] = runtime
    control = arguments["transaction_control"]

    forbidden_calls = []

    def prohibited(*args, **kwargs):
        forbidden_calls.append("unexpected execution")
        pytest.fail("Execution must remain unavailable.")

    monkeypatch.setattr(
        execution,
        "require_execution_authorization",
        prohibited,
    )

    monkeypatch.setattr(
        execution,
        "run_installer_process",
        prohibited,
    )

    monkeypatch.setattr(
        execution,
        "verify_installation_postcheck",
        prohibited,
    )

    monkeypatch.setattr(
        execution,
        "_register_live_execution_result",
        prohibited,
    )

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        initial = inspect_transaction(control)

        assert initial.state == "preflight_verified"
        assert initial.revision == 1

        candidates = {
            "preflight": preparation.preflight,
            "bootstrap_session": preparation.bootstrap_session,
            "dependency_session": preparation.dependency_session,
        }

        original = candidates[binding]

        reconstructed = replace(original)

        assert reconstructed == original
        assert reconstructed is not original

        candidates[binding] = reconstructed

        with pytest.raises(
            execution.ExecutionIntegrationError
        ) as captured:

            execution.execute_verified_installation(
                candidates["preflight"],
                candidates["bootstrap_session"],
                candidates["dependency_session"],
                (),
                confirmed=True,
                live_preparation=preparation,
            )

        assert str(captured.value) == (
            "Original execution preparation binding required."
        )

        assert inspect_transaction(control) == initial

        assert not forbidden_calls
        assert not execution._LIVE_EXECUTION_RESULTS
        assert not execution._LIVE_EXECUTION_ATTEMPTS

        assert (
            transaction.verify_live_preparation(preparation)
            is preparation
        )

        print("PASSED: Reconstructed binding rejected:", binding)
        print("PASSED: Original preparation remains valid.")
        print("PASSED: Persistent state unchanged.")
        print("PASSED: No authorization or process execution.")

    assert not transaction._LIVE_PREPARATIONS
    assert not transaction._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_RESULTS
    assert not execution._LIVE_EXECUTION_ATTEMPTS

    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    with runtime_instance_lock(runtime, create=False):
        pass

    print("PASSED: Private sessions and reservation released.")


@pytest.mark.parametrize("checkpoint", range(1, 12))
def test_protected_authorization_interruptions(
    bundled_local_transaction_arguments,
    protected_controller_runtime,
    protected_controller_observations,
    monkeypatch,
    checkpoint,
):
    from types import SimpleNamespace
    import subprocess

    import installer.execution_integration as execution
    import installer.transaction_integration as transaction

    from installer.shared_runtime_reservation import (
        SharedRuntimeReservationError,
    )
    from app.core.instance_lock import runtime_instance_lock

    arguments = dict(bundled_local_transaction_arguments)
    runtime = protected_controller_runtime
    arguments["runtime_root"] = runtime
    control = arguments["transaction_control"]

    checks = []
    processes = []
    postchecks = []
    live_checks = []
    validations = []
    events = []

    original_live = (
        execution._require_live_execution_preparation
    )

    original_evidence = (
        execution._verify_bound_local_runtime_evidence
    )
    original_validation = (
        execution._validate_execution_postcheck_binding
    )
    legacy_authorizations = []

    class AuthorizationInterrupted(RuntimeError):
        pass

    def observe_live(*args, **kwargs):
        actual = original_live(*args, **kwargs)

        assert actual is preparation

        live_checks.append(actual)

        return actual

    def forbid_legacy_authorization(candidate):
        legacy_authorizations.append(candidate)
        pytest.fail("Unexpected legacy authorization.")

    def authorize(candidate):
        assert candidate is preparation.preflight

        checks.append(candidate)
        number = len(checks)

        events.append(("evidence", number))

        persistent = inspect_transaction(control)

        assert persistent.transaction_id == initial.transaction_id

        assert persistent.state == (
            "preflight_verified"
            if number <= 3
            else "execution_started"
        )

        assert persistent.revision == (
            1 if number <= 3 else 2
        )

        assert persistent.installation_authorized is False
        assert persistent.network_authorized is False
        assert not execution._LIVE_EXECUTION_RESULTS

        print(
            f"AUTH {number:02d}/11:",
            persistent.state,
            "revision",
            persistent.revision,
        )

        if number == checkpoint:
            raise AuthorizationInterrupted(
                f"Authorization interrupted: {number}"
            )

    def observe_evidence(*args, **kwargs):
        assert args[0] is preparation
        assert args[1] is preparation.preflight
        result = original_evidence(*args, **kwargs)
        assert result is True
        authorize(args[1])
        return result

    def runner(command, *, cwd, env, timeout):
        index = len(processes)

        assert index < 3
        assert command == commands[index]
        assert cwd == preparation.preflight.program_root
        assert timeout == 300
        assert env == environments[index]
        assert env["PIP_NO_INDEX"] == "1"
        assert env["PIP_NO_CACHE_DIR"] == "1"

        assert len(checks) == (4, 6, 8)[index]
        assert len(checks) < checkpoint

        persistent = inspect_transaction(control)

        assert persistent.state == "execution_started"
        assert persistent.revision == 2
        assert not execution._LIVE_EXECUTION_RESULTS

        processes.append(command)
        events.append(("process", len(processes)))

        print("SIMULATED PROCESS:", index)

        return SimpleNamespace(returncode=0)

    def postcheck(candidate, wheels):
        assert checkpoint == 11
        assert len(checks) == 10
        assert len(processes) == 3
        assert candidate == preparation.preflight
        assert wheels == ()
        assert not postchecks

        postchecks.append(candidate)
        events.append(("postcheck", 1))

        from installer.installed_packages import (
            compare_installed_packages,
        )
        from installer.installed_file_integrity import (
            InstalledFileVerification,
        )

        # Synthetic evidence for interruption testing only.
        # Registration is forbidden in every test case.
        inventory = (("pip", "25.1.1"),)
        return execution.InstallationPostcheck(
            program_root=candidate.program_root,
            environment_root=candidate.program_root / ".venv",
            dependency_lock_sha256=candidate.dependency_lock_sha256,
            packages=compare_installed_packages(
                inventory, inventory,
            ),
            files=InstalledFileVerification(
                verified_files=1,
                verified_bytes=10,
            ),
            complete_inventory_verified=True,
            generated_scripts_verified=True,
        )

    def validate_result(result, candidate, root):
        assert checkpoint == 11
        assert len(checks) == 10
        assert len(processes) == 3
        assert len(postchecks) == 1
        assert candidate == preparation.preflight
        assert root == candidate.program_root
        assert result.postcheck.program_root == root

        assert result.completed_phases == (
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
            "installation_postcheck",
        )

        assert not validations
        assert not execution._LIVE_EXECUTION_RESULTS

        checked = original_validation(
            result, candidate, root,
        )
        assert checked is result
        validations.append(result)

        print("RESULT VALIDATION BOUNDARY: OK")

    def forbidden_registration(*args, **kwargs):
        pytest.fail(
            "Result registration after denied authorization."
        )

    def forbidden_process(*args, **kwargs):
        pytest.fail("Unexpected real subprocess execution.")

    monkeypatch.setattr(
        execution,
        "_require_live_execution_preparation",
        observe_live,
    )

    monkeypatch.setattr(
        execution,
        "require_execution_authorization",
        forbid_legacy_authorization,
    )

    monkeypatch.setattr(
        execution,
        "_verify_bound_local_runtime_evidence",
        observe_evidence,
    )

    import installer.supervised_execution_adapter as supervisor_adapter

    def simulated_supervised_phase(
        candidate,
        *,
        phase,
        expected_backend_sha256,
        timeout=300,
        local_confirmed=False,
        local_runtime_result=None,
    ):
        assert candidate is preparation
        assert local_confirmed is True
        assert local_runtime_result is not None
        assert expected_backend_sha256 == (
            "523da3e7399044be5163aee6f57a77a6"
            "bef7454376e28f0a0627920bae1b76b6"
        )

        bootstrap = candidate.preflight.bootstrap
        plan = candidate.dependency_session.plan

        phase_commands = {
            "offline_bootstrap": (
                bootstrap.command,
                dict(bootstrap.bootstrap.execution_environment),
            ),
            "offline_dependencies": (
                plan.installation_command,
                dict(plan.execution_environment),
            ),
            "dependency_check": (
                plan.verification_command,
                dict(plan.execution_environment),
            ),
        }

        assert phase in phase_commands
        command, environment = phase_commands[phase]

        return runner(
            command,
            cwd=candidate.preflight.program_root,
            env=environment,
            timeout=timeout,
        )

    monkeypatch.setattr(
        supervisor_adapter,
        "execute_supervised_phase",
        simulated_supervised_phase,
    )


    monkeypatch.setattr(
        execution,
        "verify_installation_postcheck",
        postcheck,
    )

    monkeypatch.setattr(
        execution,
        "_validate_execution_postcheck_binding",
        validate_result,
    )

    monkeypatch.setattr(
        execution,
        "_register_live_execution_result",
        forbidden_registration,
    )

    import installer.process_supervisor_execution as diagnostic_supervisor

    original_diagnostic_supervisor = (
        diagnostic_supervisor.run_supervised_installer_process
    )
    original_diagnostic_popen = subprocess.Popen

    def run_real_diagnostic(candidate, **kwargs):
        assert candidate is preparation
        assert kwargs.get("phase") == "runtime_scheme_probe"
        assert kwargs.get("extended_diagnostics") is True
        assert kwargs.get("expected_backend_sha256") == (
            "523da3e7399044be5163aee6f57a77a6b"
            "ef7454376e28f0a0627920bae1b76b6"
        )

        assert subprocess.Popen is forbidden_process

        with monkeypatch.context() as diagnostic_patch:
            diagnostic_patch.setattr(
                subprocess,
                "Popen",
                original_diagnostic_popen,
            )

            result = original_diagnostic_supervisor(
                candidate,
                **kwargs,
            )

        assert subprocess.Popen is forbidden_process
        assert type(result.returncode) is int
        assert result.returncode == 0
        assert result.runtime_scheme_evidence is not None
        assert result.isolation_observations is not None

        print("Echte Laufzeitdiagnose abgeschlossen: OK")
        print("Subprozesssperre wiederhergestellt: OK")

        return result

    monkeypatch.setattr(
        diagnostic_supervisor,
        "run_supervised_installer_process",
        run_real_diagnostic,
    )

    monkeypatch.setattr(
        subprocess,
        "Popen",
        forbidden_process,
    )


    assert not transaction._LIVE_PREPARATIONS
    assert not transaction._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_RESULTS
    assert not execution._LIVE_EXECUTION_ATTEMPTS

    with pytest.raises(
        (
            AuthorizationInterrupted,
            SharedRuntimeReservationError,
        )
    ) as failure:

        with prepare_verified_transaction(
            **arguments,
            operation="install",
        ) as preparation:

            initial = inspect_transaction(control)

            assert initial.state == "preflight_verified"
            assert initial.revision == 1

            bootstrap = preparation.preflight.bootstrap
            plan = preparation.dependency_session.plan

            commands = (
                bootstrap.command,
                plan.installation_command,
                plan.verification_command,
            )

            environments = (
                dict(bootstrap.bootstrap.execution_environment),
                dict(plan.execution_environment),
                dict(plan.execution_environment),
            )

            execution.execute_verified_installation(
                preparation.preflight,
                preparation.bootstrap_session,
                preparation.dependency_session,
                (),
                confirmed=True,
                local_backend_sha256="523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6",
                live_preparation=preparation,
            )

            pytest.fail(
                "Execution continued after denied authorization."
            )

    causes = []
    cause = failure.value

    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__

    assert any(
        type(item) is AuthorizationInterrupted
        and str(item) == (
            f"Authorization interrupted: {checkpoint}"
        )
        for item in causes
    ), causes

    expected_processes = sum(
        checkpoint > number
        for number in (4, 6, 8)
    )

    assert len(checks) == checkpoint
    assert len(live_checks) == 5 * checkpoint
    assert not legacy_authorizations
    print("Live-Checkpoints:", len(live_checks))
    assert len(processes) == expected_processes
    assert tuple(processes) == commands[:expected_processes]

    assert len(postchecks) == int(checkpoint == 11)
    assert len(validations) == int(checkpoint == 11)

    expected_events = []

    for number in range(1, checkpoint + 1):
        expected_events.append(("evidence", number))

        if number == checkpoint:
            break

        if number in (4, 6, 8):
            expected_events.append(
                ("process", (number - 2) // 2)
            )

        if number == 10:
            expected_events.append(("postcheck", 1))

    assert events == expected_events

    assert all(
        item is preparation
        for item in live_checks
    )

    assert len(
        protected_controller_observations["captures"]
    ) == 1

    final = inspect_transaction(control)

    expected_state = (
        "aborted"
        if checkpoint <= 3
        else "recovery_required"
    )

    expected_revision = (
        2 if checkpoint <= 3 else 3
    )

    assert final.state == expected_state
    assert final.revision == expected_revision
    assert final.transaction_id == initial.transaction_id

    assert final.preparation_only is True
    assert final.execution_performed is False
    assert final.installation_authorized is False
    assert final.network_authorized is False

    assert not transaction._LIVE_PREPARATIONS
    assert not transaction._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_RESULTS
    assert not execution._LIVE_EXECUTION_ATTEMPTS

    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    with pytest.raises(
        transaction.TransactionIntegrationError
    ):
        transaction.verify_live_preparation(preparation)

    with runtime_instance_lock(runtime, create=False):
        pass

    print(
        f"PASSED: Authorization checkpoint {checkpoint:02d}/11"
    )
    print("PASSED: Exact authorization rejection.")
    print("PASSED: Simulated processes:", len(processes))
    print("PASSED: Simulated postchecks:", len(postchecks))
    print("PASSED: Persistent state:", final.state)
    print("PASSED: Persistent revision:", final.revision)
    print("PASSED: No result registration.")
    print("PASSED: No further execution.")
    print("PASSED: Registries and private sessions cleared.")
    print("PASSED: Runtime reservation released.")


def test_real_transaction_isolation_binding(
    transaction_arguments,
    protected_controller_runtime,
):
    """Bind isolation arguments to an original live transaction."""

    from dataclasses import replace
    import pytest

    from installer import process_isolation as isolation
    from installer import transaction_integration as transaction

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    with transaction.prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        assert type(preparation) is transaction.VerifiedPreparation

        assert transaction.verify_live_preparation(
            preparation
        ) is preparation

        bootstrap = preparation.bootstrap_session
        dependency = preparation.dependency_session

        assert bootstrap is not None
        assert dependency is not None

        program = preparation.preflight.program_root
        environment = bootstrap.environment.environment_root

        assert environment == program / ".venv"

        assert bootstrap.root == (
            preparation.bootstrap_session_root
        )

        assert dependency.root == (
            preparation.dependency_session_root
        )

        generated = (
            isolation.prepare_transaction_isolation_arguments(
                preparation
            )
        )

        assert isinstance(generated, tuple)

        assert generated == isolation.prepare_isolation_arguments(
            program_root=program,
            environment=environment,
            package_directories=(
                bootstrap.root,
                dependency.root,
            ),
        )

        assert generated.count("--bind") == 1

        index = generated.index("--bind")

        assert generated[index + 1:index + 3] == (
            str(environment),
            str(environment),
        )

        readonly = [
            generated[index + 1:index + 3]
            for index, value in enumerate(generated)
            if value == "--ro-bind"
        ]

        assert readonly == [
            ("/usr", "/usr"),
            ("/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/certs/ca-certificates.crt"),
            (str(bootstrap.root), str(bootstrap.root)),
            (str(dependency.root), str(dependency.root)),
        ]

        assert (" /", "/") not in readonly
        assert ("/", "/") not in readonly

        assert "--unshare-net" in generated
        assert "--unshare-pid" in generated
        assert "--unshare-ipc" in generated
        assert "--clearenv" in generated

        reconstructed = replace(preparation)

        assert reconstructed is not preparation

        with pytest.raises(isolation.ProcessIsolationError):
            isolation.prepare_transaction_isolation_arguments(
                reconstructed
            )

        assert transaction.verify_live_preparation(
            preparation
        ) is preparation

        with pytest.raises(
            isolation.ProcessIsolationError,
            match="Production isolation capability unavailable",
        ):
            isolation.require_production_isolation()

        bootstrap_root = bootstrap.root
        dependency_root = dependency.root

    assert not bootstrap_root.exists()
    assert not dependency_root.exists()

    with pytest.raises(isolation.ProcessIsolationError):
        isolation.prepare_transaction_isolation_arguments(
            preparation
        )

    with pytest.raises(isolation.ProcessIsolationError):
        isolation.prepare_transaction_isolation_arguments(
            reconstructed
        )

    print("Originale Transaktionsverifikation: JA")
    print("Originale Mount-Bindung: OK")
    print("Nachgebildete Vorbereitung abgelehnt: JA")
    print("Abgelaufene Vorbereitung abgelehnt: JA")
    print("Paketsitzungen entfernt: JA")
    print("Produktionssperre aktiv: JA")


def test_real_pinned_transaction_isolation(
    transaction_arguments,
    protected_controller_runtime,
):
    """Verify descriptor binding to an original live transaction."""

    import os
    import pytest
    from dataclasses import replace

    from installer import process_isolation as isolation
    from installer import transaction_integration as transaction

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    with transaction.prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        assert transaction.verify_live_preparation(
            preparation
        ) is preparation

        bootstrap = preparation.bootstrap_session
        dependency = preparation.dependency_session

        environment = bootstrap.environment.environment_root

        paths = (
            environment,
            bootstrap.root,
            dependency.root,
        )

        original_arguments = (
            isolation.prepare_transaction_isolation_arguments(
                preparation
            )
        )

        with isolation.prepare_pinned_transaction_isolation(
            preparation
        ) as result:

            generated, descriptors = result

            assert len(descriptors) == 3
            assert len(set(descriptors)) == 3

            for path, fd in zip(paths, descriptors):

                expected = path.stat()
                actual = os.fstat(fd)

                assert actual.st_dev == expected.st_dev
                assert actual.st_ino == expected.st_ino
                assert not os.get_inheritable(fd)

                assert (
                    str(fd)
                ) in generated

            expected_arguments = list(original_arguments)

            mapping = dict(zip(paths, descriptors))

            for index, value in enumerate(original_arguments):

                if value not in ("--bind", "--ro-bind"):
                    continue

                from pathlib import Path

                source = Path(
                    original_arguments[index + 1]
                )

                if source in mapping:
                    expected_arguments[index] = (
                        "--bind-fd"
                        if value == "--bind"
                        else "--ro-bind-fd"
                    )

                    expected_arguments[index + 1] = str(
                        mapping[source]
                    )

            assert generated == tuple(expected_arguments)

            assert generated.count("--bind-fd") == 1
            assert generated.count("--ro-bind-fd") == 2
            assert "--bind" not in generated
            assert not any(
                value.startswith("/proc/self/fd/")
                for value in generated
            )

            index = generated.index("--bind-fd")

            assert generated[index + 1:index + 3] == (
                str(descriptors[0]),
                str(environment),
            )

            assert "--unshare-net" in generated
            assert "--clearenv" in generated

            assert transaction.verify_live_preparation(
                preparation
            ) is preparation

            with pytest.raises(
                isolation.ProcessIsolationError,
                match="Production isolation capability unavailable",
            ):
                isolation.require_production_isolation()

        for fd in descriptors:
            with pytest.raises(OSError):
                os.fstat(fd)

        reconstructed = replace(preparation)

        with pytest.raises(isolation.ProcessIsolationError):
            with isolation.prepare_pinned_transaction_isolation(
                reconstructed
            ):
                raise AssertionError(
                    "Reconstructed preparation accepted."
                )

        assert transaction.verify_live_preparation(
            preparation
        ) is preparation

        bootstrap_root = bootstrap.root
        dependency_root = dependency.root

    assert not bootstrap_root.exists()
    assert not dependency_root.exists()

    with pytest.raises(isolation.ProcessIsolationError):
        with isolation.prepare_pinned_transaction_isolation(
            preparation
        ):
            raise AssertionError(
                "Expired preparation accepted."
            )

    print("Originale Transaktionsbindung: OK")
    print("Alle drei Mount-Deskriptoren: OK")
    print("Originale Mount-Argumente erhalten: JA")
    print("Deskriptoren geschlossen: JA")
    print("Nachgebildete Vorbereitung abgelehnt: JA")
    print("Abgelaufene Vorbereitung abgelehnt: JA")
    print("Paketsitzungen entfernt: JA")


def test_real_pinned_transaction_cleanup(
    transaction_arguments,
    protected_controller_runtime,
):
    """Verify descriptor cleanup after an interrupted handoff."""

    import os
    import pytest

    from installer import process_isolation as isolation
    from installer import transaction_integration as transaction

    class SimulatedHandoffFailure(Exception):
        pass

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    with transaction.prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        with pytest.raises(SimulatedHandoffFailure):

            with isolation.prepare_pinned_transaction_isolation(
                preparation
            ) as result:

                generated, descriptors = result

                assert len(descriptors) == 3

                for fd in descriptors:
                    assert os.fstat(fd)

                raise SimulatedHandoffFailure()

        for fd in descriptors:
            with pytest.raises(OSError):
                os.fstat(fd)

        assert transaction.verify_live_preparation(
            preparation
        ) is preparation

        with isolation.prepare_pinned_transaction_isolation(
            preparation
        ) as result:

            _, new_descriptors = result

            assert len(new_descriptors) == 3

            for fd in new_descriptors:
                assert os.fstat(fd)

        for fd in new_descriptors:
            with pytest.raises(OSError):
                os.fstat(fd)

        bootstrap_root = preparation.bootstrap_session.root
        dependency_root = preparation.dependency_session.root

    assert not bootstrap_root.exists()
    assert not dependency_root.exists()

    print("Simulierter Uebergabefehler behandelt: JA")
    print("Deskriptoren nach Fehler geschlossen: JA")
    print("Originale Vorbereitung weiterhin gueltig: JA")
    print("Erneute Deskriptorvorbereitung erfolgreich: JA")




def test_real_isolated_process_preparation(
    transaction_arguments,
    protected_controller_runtime,
    monkeypatch,
):
    import os
    from dataclasses import replace

    import pytest

    from installer import process_execution as execution
    from installer import process_isolation as isolation
    from installer import transaction_integration as transaction

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    backend_digest = "a" * 64
    backend_calls = []

    def verify_backend(expected):
        assert expected == backend_digest
        backend_calls.append(expected)
        return expected

    monkeypatch.setattr(
        isolation,
        "verify_isolation_backend_identity",
        verify_backend,
    )

    def forbidden(*args, **kwargs):
        raise AssertionError(
            "Real process execution is forbidden."
        )

    monkeypatch.setattr(
        execution.subprocess,
        "Popen",
        forbidden,
    )

    completed = []
    all_descriptors = []

    with transaction.prepare_verified_transaction(
        **arguments
    ) as preparation:

        assert (
            transaction.verify_live_preparation(
                preparation
            )
            is preparation
        )

        bootstrap = preparation.bootstrap_session
        dependency = preparation.dependency_session

        assert bootstrap is not None
        assert dependency is not None

        environment = bootstrap.environment.environment_root

        roots = (
            environment,
            preparation.bootstrap_session_root,
            preparation.dependency_session_root,
        )

        commands = {
            "offline_bootstrap":
                preparation.preflight.bootstrap.command,
            "offline_dependencies":
                dependency.plan.installation_command,
            "dependency_check":
                dependency.plan.verification_command,
        }

        for phase, expected_command in commands.items():

            with execution.prepare_isolated_installer_process(
                preparation,
                phase=phase,
                expected_backend_sha256=backend_digest,
                timeout=120,
            ) as result:

                command, descriptors, timeout = result

                assert command[0] == "/usr/bin/bwrap"
                assert command.count("--bind-fd") == 1
                assert command.count("--ro-bind-fd") == 2
                assert "--bind" not in command

                assert command[
                    command.index("--") + 1:
                ] == expected_command

                assert timeout == 120
                assert len(descriptors) == 3
                assert len(set(descriptors)) == 3

                for fd, root in zip(
                    descriptors, roots
                ):
                    actual = os.fstat(fd)
                    expected = root.stat()

                    assert (
                        actual.st_dev,
                        actual.st_ino,
                    ) == (
                        expected.st_dev,
                        expected.st_ino,
                    )

                    assert not os.get_inheritable(fd)

                assert (
                    transaction.verify_live_preparation(
                        preparation
                    )
                    is preparation
                )

                all_descriptors.extend(descriptors)

            for fd in descriptors:
                with pytest.raises(OSError):
                    os.fstat(fd)

            completed.append(phase)

        assert completed == [
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
        ]

        assert backend_calls == [
            backend_digest
        ] * 6

        replacement = replace(preparation)

        assert replacement is not preparation

        with pytest.raises(
            execution.ProcessExecutionError,
            match="Live process preparation unavailable",
        ):
            with execution.prepare_isolated_installer_process(
                replacement,
                phase="dependency_check",
                expected_backend_sha256=backend_digest,
            ):
                raise AssertionError(
                    "Replacement preparation accepted."
                )

        assert (
            transaction.verify_live_preparation(
                preparation
            )
            is preparation
        )

        with pytest.raises(
            isolation.ProcessIsolationError,
            match="Production isolation capability unavailable",
        ):
            isolation.require_production_isolation()

    assert len(all_descriptors) == 9

    for root in roots[1:]:
        assert not root.exists()

    with pytest.raises(
        execution.ProcessExecutionError,
        match="Live process preparation unavailable",
    ):
        with execution.prepare_isolated_installer_process(
            preparation,
            phase="dependency_check",
            expected_backend_sha256=backend_digest,
        ):
            raise AssertionError(
                "Expired preparation accepted."
            )

    assert backend_calls == [
        backend_digest
    ] * 6



@pytest.fixture
def bundled_local_transaction_arguments(
    transaction_arguments,
    protected_controller_runtime,
    tmp_path,
):
    """Use release-bound wheels only in bundled local tests."""
    import hashlib
    from pathlib import Path

    arguments = dict(transaction_arguments)
    arguments["runtime_root"] = protected_controller_runtime

    project = Path(__file__).resolve().parents[1]
    program = arguments["program_root"]
    bootstrap = arguments["bootstrap_source"]
    dependency = arguments["dependency_source"]

    for directory in (program, bootstrap, dependency):
        assert directory.resolve().is_relative_to(
            tmp_path.resolve()
        )

    for directory in (bootstrap, dependency):
        for old in directory.iterdir():
            assert old.is_file()
            assert not old.is_symlink()
            assert old.suffix == ".whl"
            old.unlink()

    bootstrap_files = (('app/resources/installer_bootstrap_wheels/pip-25.1.1-py3-none-any.whl', '2b5bcfb34fdd1ec0c864cb9029e69831cf95a02570382ca56b62bef08c1cbf1d'),)
    dependency_files = (('app/resources/installer_wheels/annotated_doc-0.0.6-py3-none-any.whl', '361ca0950cc7082f53fa69e9328409f40a62c61e57e0a47e1825a08078a58a53'), ('app/resources/installer_wheels/annotated_types-0.8.0-py3-none-any.whl', 'f072f4d804ea359e4eaf198b1af7a8b0943881a87f31bb764f8bf219bb9419e0'), ('app/resources/installer_wheels/anyio-4.16.0-py3-none-any.whl', 'c66ae634e0b8228396b801741beb3294326d4b6102f7bba4041c0dfb58c29026'), ('app/resources/installer_wheels/click-8.5.1-py3-none-any.whl', '8bb5376d2006950386f8c6427613334a2acadc5f559cb80e638d00b4df957e37'), ('app/resources/installer_wheels/fastapi-0.163.2-py3-none-any.whl', '825a8fdd18d7bfcb1b86735e9805c59b7400d55c4060d3df5331b62ae452f004'), ('app/resources/installer_wheels/h11-0.16.0-py3-none-any.whl', '63cf8bbe7522de3bf65932fda1d9c2772064ffb3dae62d55932da54b31cb6c86'), ('app/resources/installer_wheels/idna-3.20-py3-none-any.whl', 'ab7ae7122974553370f0bdb919e1a960b2cd1bc1ef0276416d896db81c14582c'), ('app/resources/installer_wheels/opentelemetry_api-1.45.2-py3-none-any.whl', '2cbd737377e710ee740d261c94e93fa0f08e6d037c18f17513cc0a2d94479a34'), ('app/resources/installer_wheels/packaging-26.4-py3-none-any.whl', '81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2'), ('app/resources/installer_wheels/pydantic-2.14.3-py3-none-any.whl', '3f7b347782ab7e4cf4c798496ae3a82787d9f21ec12676a9c564355eeef8daa8'), ('app/resources/installer_wheels/pydantic_core-2.50.4-cp314-cp314-manylinux2014_x86_64.manylinux_2_17_x86_64.whl', 'f1d62fb172db35c6478c9323da34ff37d1f3d37d7d44337a9d94ba8c583e5730'), ('app/resources/installer_wheels/starlette-1.10.0-py3-none-any.whl', '478c0ab3b4ced6e82719849c118fa406f0278a3499c1a898cd15cd31bdc38ce4'), ('app/resources/installer_wheels/typing_extensions-4.16.0-py3-none-any.whl', '481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8'), ('app/resources/installer_wheels/typing_inspection-0.4.5-py3-none-any.whl', 'bc210535442b39e1bf2805e0c7a17dfd6a4ace760c84c7f7d16245d23a6b1c39'), ('app/resources/installer_wheels/uvicorn-0.54.0-py3-none-any.whl', '505bdb0f318731d45f1f712071fc781a8981f6847a31c902c9f5e652d4f67faf'))

    for directory, records in (
        (bootstrap, bootstrap_files),
        (dependency, dependency_files),
    ):
        for relative, expected in records:
            source = project / relative
            assert not source.is_symlink()

            raw = source.read_bytes()
            assert hashlib.sha256(raw).hexdigest() == expected

            target = directory / source.name
            assert not target.exists()
            target.write_bytes(raw)
            target.chmod(0o600)

            assert hashlib.sha256(
                target.read_bytes()
            ).hexdigest() == expected

    lock = (project / 'app/resources/installer_dependency.lock').read_bytes()

    assert hashlib.sha256(lock).hexdigest() == 'b2180c009222e8345f598aea851a25a080d6f6f1ab43aba136a5d04da5450d14'

    requirements = (project / "requirements.txt").read_bytes()
    (program / "requirements.txt").write_bytes(requirements)

    binary = program / ".venv" / "bin"
    activation = binary / "activate"

    if not activation.exists():
        activation.write_text(
            "# Isolated test activation fixture\n",
            encoding="utf-8",
        )
        activation.chmod(0o600)

    arguments["lock_document"] = lock

    assert len(tuple(bootstrap.glob("*.whl"))) == 1
    assert len(tuple(dependency.glob("*.whl"))) == 15

    old_control = arguments["dependency_control"]
    new_control = old_control.with_name("installer-control")

    assert old_control.name == "installer control"
    assert old_control.is_dir()
    assert not old_control.is_symlink()
    assert not new_control.exists()

    old_control.rename(new_control)
    arguments["dependency_control"] = new_control

    print("Alter Kontrollpfad:", old_control)
    print("Neuer Kontrollpfad:", new_control)
    print("Kontrollpfad ohne Leerzeichen: OK")

    return arguments


def test_bundled_local_transaction_preflight(
    bundled_local_transaction_arguments,
):
    from installer.execution_integration import (
        verify_local_execution_prerequisites,
    )

    arguments = bundled_local_transaction_arguments

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:
        preflight = preparation.preflight

        assert preflight.bootstrap_packages == ("pip",)
        assert len(preflight.dependency_packages) == 15
        assert len(preflight.inventory.wheels) == 16
        assert preflight.dependency_lock_sha256 == 'b2180c009222e8345f598aea851a25a080d6f6f1ab43aba136a5d04da5450d14'

        verify_local_execution_prerequisites(
            preparation,
            preflight,
            expected_backend_sha256='523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6',
            confirmed=True,
        )

        assert preflight.installation_authorized is False
        assert preflight.network_authorized is False
        assert preflight.execution_performed is False


def test_bundled_local_transaction_runtime_evidence(
    bundled_local_transaction_arguments,
):
    import hashlib
    from installer.transaction_integration import (
        prepare_verified_transaction,
        verify_live_preparation,
    )
    from installer.execution_integration import (
        _collect_local_runtime_evidence,
        verify_local_execution_prerequisites,
    )
    from installer.process_execution import (
        ProcessExecutionResult,
    )

    arguments = dict(
        bundled_local_transaction_arguments
    )

    backend_digest = (
        "523da3e7399044be5163aee6f57a77a6b"
        "ef7454376e28f0a0627920bae1b76b6"
    )

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        preflight = preparation.preflight

        assert verify_live_preparation(
            preparation
        ) is preparation

        assert preflight.bootstrap_packages == ("pip",)
        assert len(preflight.dependency_packages) == 15

        verify_local_execution_prerequisites(
            preparation,
            preflight,
            expected_backend_sha256=backend_digest,
            confirmed=True,
        )

        print("Originale Transaktionsvorbereitung: OK")
        print("Originales Paketinventar: OK")
        print("Starte echte isolierte Laufzeitdiagnose")

        result = _collect_local_runtime_evidence(
            preparation,
            expected_backend_sha256=backend_digest,
            timeout=120,
            confirmed=True,
            extended_diagnostics=True,
        )

        assert type(result) is ProcessExecutionResult
        assert type(result.returncode) is int
        assert result.returncode == 0

        assert result.runtime_scheme_evidence is not None
        assert result.runtime_scheme_evidence.destination_paths_match is True

        assert type(result.isolation_observations) is bytes
        assert hashlib.sha256(
            result.isolation_observations
        ).hexdigest() == result.isolation_observations_sha256

        assert verify_live_preparation(
            preparation
        ) is preparation

        verify_local_execution_prerequisites(
            preparation,
            preflight,
            expected_backend_sha256=backend_digest,
            confirmed=True,
        )

        assert preflight.execution_performed is False
        assert preflight.installation_authorized is False
        assert preflight.network_authorized is False
        assert preflight.release_authentication_verified is False

        print("Laufzeitschema: OK")
        print("Isolationsbeobachtungen: OK")
        print("Originalbindung nach Diagnose: OK")
        print("Keine Installationsfreigabe: OK")
        print("Keine Netzwerkfreigabe: OK")
        print("Laufzeit SHA256:", result.runtime_scheme_sha256)
        print("Isolation SHA256:", result.isolation_observations_sha256)

def test_bundled_local_transaction_actual_execution(
    bundled_local_transaction_arguments,
    tmp_path,
):
    """Real isolated installation of the complete bundled inventory."""
    import hashlib

    from installer import execution_integration as execution
    from installer import transaction_integration as integration
    from installer.wheel_storage import (
        VerifiedWheel,
        parse_wheel_filename,
    )
    from app.core.instance_lock import runtime_instance_lock

    arguments = dict(bundled_local_transaction_arguments)

    program = arguments["program_root"]
    control = arguments["transaction_control"]
    runtime = arguments["runtime_root"]

    for key in (
        "program_root",
        "bootstrap_source",
        "dependency_source",
        "transaction_control",
        "bootstrap_control",
        "dependency_control",
        "runtime_root",
    ):
        directory = arguments[key]
        assert directory.resolve().is_relative_to(
            tmp_path.resolve()
        ), key

    assert not tuple(
        (program / ".venv").rglob("*.dist-info")
    )

    backend_digest = (
        "523da3e7399044be5163aee6f57a77a6b"
        "ef7454376e28f0a0627920bae1b76b6"
    )

    print("Temporaeres Testprogramm:", program)
    print("Temporaere Laufzeit:", runtime)
    print("Keine produktive Installation: OK")

    with prepare_verified_transaction(
        **arguments,
        operation="install",
    ) as preparation:

        preflight = preparation.preflight
        initial = inspect_transaction(control)

        assert initial.state == "preflight_verified"
        assert initial.revision == 1

        assert integration.verify_live_preparation(
            preparation
        ) is preparation

        assert preflight.bootstrap_packages == ("pip",)
        assert len(preflight.dependency_packages) == 15
        assert len(preflight.inventory.wheels) == 16

        paths = tuple(sorted(
            preparation.bootstrap_session.wheel_root.glob("*.whl")
        )) + tuple(sorted(
            preparation.dependency_session.wheel_root.glob("*.whl")
        ))

        assert len(paths) == 16

        wheels = tuple(
            (
                path,
                VerifiedWheel(
                    filename=path.name,
                    identity=parse_wheel_filename(path.name),
                    size=path.stat().st_size,
                    sha256=hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest(),
                ),
            )
            for path in paths
        )

        expected = {
            (item.filename, item.sha256)
            for item in preflight.inventory.wheels
        }

        actual = {
            (wheel.filename, wheel.sha256)
            for path, wheel in wheels
        }

        assert actual == expected
        assert len(actual) == 16

        for path, wheel in wheels:
            assert path.is_file()
            assert not path.is_symlink()
            print("VERIFIED WHEEL:", wheel.filename, wheel.sha256)

        print("Originales Paketinventar: 16/16 OK")
        print("Starte echte isolierte Offline-Installation")

        result = execution.execute_verified_installation(
            preflight,
            preparation.bootstrap_session,
            preparation.dependency_session,
            wheels,
            confirmed=True,
            timeout=300,
            live_preparation=preparation,
            local_backend_sha256=backend_digest,
        )

        assert result.completed_phases == (
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
            "installation_postcheck",
        )

        assert result.execution_performed is True
        assert result.installation_complete is False
        assert result.startup_authorized is False
        assert result.production_authorized is False

        evidence = result.postcheck

        for field in (
            "package_inventory_verified",
            "unchanged_wheel_files_verified",
            "site_packages_paths_verified",
            "complete_inventory_verified",
            "generated_scripts_verified",
            "execution_verified",
        ):
            assert getattr(evidence, field) is True, field
            print("VERIFIED:", field)

        for field in (
            "release_authentication_verified",
            "installation_complete",
            "startup_authorized",
            "production_authorized",
        ):
            assert getattr(evidence, field) is False, field

        assert evidence.expected_files
        assert evidence.generated_script_records
        assert evidence.environment_path_inventory

        assert evidence.program_root == program
        assert evidence.environment_root == program / ".venv"

        print("Verifizierte Dateien:", len(evidence.expected_files))
        print("Verifizierte Skripte:", len(evidence.generated_script_records))

        for path, wheel in wheels:
            assert hashlib.sha256(
                path.read_bytes()
            ).hexdigest() == wheel.sha256

        print("Wheel-Integritaet nach Installation: OK")

        assert execution.require_live_execution_result(
            preparation,
            result,
        ) is result

        verified = inspect_transaction(control)

        assert verified.state == "execution_verified"
        assert verified.revision == 3
        assert verified.transaction_id == initial.transaction_id
        assert verified.installation_authorized is False
        assert verified.network_authorized is False

        print("Echte Offline-Installation abgeschlossen: OK")
        print("Persistente Ausfuehrungsevidenz: OK")

    final = inspect_transaction(control)

    assert final.state == "recovery_required"
    assert final.revision == 4
    assert final.transaction_id == initial.transaction_id
    assert final.installation_authorized is False
    assert final.network_authorized is False
    assert final.execution_performed is False

    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    assert not integration._LIVE_PREPARATIONS
    assert not integration._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS

    with runtime_instance_lock(runtime, create=False):
        pass

    print("Unabhaengige Abschlusspruefung: OK")
    print("Private Sessions bereinigt: OK")
    print("Laufzeitreservierung freigegeben: OK")
    print("Keine Produktionsautorisierung: OK")


@pytest.mark.parametrize(
    "stop_at",
    (1, 2, 6, 11, 16, 21, 24, 33, 36, 45, 48, 63, 64),
)
def test_actual_local_live_checkpoint_interruptions(bundled_local_transaction_arguments, tmp_path, monkeypatch, stop_at):
    import hashlib
    from installer import execution_integration as execution
    from installer import transaction_integration as integration
    from installer.wheel_storage import VerifiedWheel, parse_wheel_filename
    import installer.execution_integration as execution
    import installer.transaction_integration as transaction
    from installer.shared_runtime_reservation import SharedRuntimeReservationError
    from app.core.instance_lock import runtime_instance_lock
    arguments = dict(bundled_local_transaction_arguments)
    control = arguments['transaction_control']
    runtime = arguments['runtime_root']
    for key in ('program_root', 'runtime_root', 'transaction_control'):
        assert Path(arguments[key]).resolve().is_relative_to(tmp_path.resolve())
    original_live = execution._require_live_execution_preparation
    checks = []

    import installer.supervised_execution_adapter as adapter

    original_phase = adapter.execute_supervised_phase
    original_postcheck = execution.verify_installation_postcheck
    original_validation = execution._validate_execution_postcheck_binding

    phases = []
    completed = []
    postchecks = []
    validations = []

    expected_phases = (
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    )

    def observe_phase(candidate, *args, **kwargs):
        assert candidate is preparation
        phase = kwargs["phase"]
        assert phase == expected_phases[len(phases)]
        phases.append(phase)

        result = original_phase(candidate, *args, **kwargs)

        completed.append(phase)
        print("REAL PHASE COMPLETED:", phase)
        return result

    def observe_postcheck(candidate, wheels):
        assert candidate == preparation.preflight
        assert tuple(completed) == expected_phases
        assert len(wheels) == 16
        result = original_postcheck(candidate, wheels)
        postchecks.append(result)
        print("REAL POSTCHECK COMPLETED")
        return result

    def observe_validation(result, candidate, root):
        assert candidate == preparation.preflight
        assert root == candidate.program_root
        assert result.postcheck.program_root == root
        assert tuple(completed) == expected_phases
        assert len(postchecks) == 1
        assert result.completed_phases == (
            *expected_phases,
            "installation_postcheck",
        )

        if validations:
            assert validations[0] is result

        value = original_validation(result, candidate, root)
        validations.append(result)
        print("REAL RESULT VALIDATION:", len(validations))
        return value

    monkeypatch.setattr(
        adapter, "execute_supervised_phase", observe_phase
    )
    monkeypatch.setattr(
        execution, "verify_installation_postcheck",
        observe_postcheck
    )
    monkeypatch.setattr(
        execution, "_validate_execution_postcheck_binding",
        observe_validation
    )

    class CheckpointStop(RuntimeError):
        pass

    def observe_live(*args, **kwargs):
        actual = original_live(*args, **kwargs)
        assert actual is preparation
        checks.append(actual)
        number = len(checks)
        persistent = inspect_transaction(control)
        expected_state = 'preflight_verified' if number <= 16 else 'execution_started' if number <= 63 else 'execution_verified'
        expected_revision = 1 if number <= 16 else 2 if number <= 63 else 3
        assert persistent.state == expected_state
        assert persistent.revision == expected_revision
        registered = execution._LIVE_EXECUTION_RESULTS.get(id(preparation))
        if number <= 63:
            assert registered is None
        else:
            assert registered is not None
            assert registered[0] is preparation
        print('LIVE:', number, persistent.state, persistent.revision, 'registered:', registered is not None)
        if number == stop_at:
            raise CheckpointStop(f'Intentional local checkpoint stop: {number}')
        return actual

    def forbidden_authorization(*args, **kwargs):
        pytest.fail('Unexpected legacy production authorization.')
    monkeypatch.setattr(execution, '_require_live_execution_preparation', observe_live)
    monkeypatch.setattr(execution, 'require_execution_authorization', forbidden_authorization)
    with pytest.raises((CheckpointStop, SharedRuntimeReservationError)) as failure:
        with prepare_verified_transaction(**arguments, operation='install') as preparation:
            assert inspect_transaction(control).state == 'preflight_verified'
            preflight = preparation.preflight
            initial = inspect_transaction(control)
            assert initial.state == 'preflight_verified'
            assert initial.revision == 1
            assert integration.verify_live_preparation(preparation) is preparation
            assert preflight.bootstrap_packages == ('pip',)
            assert len(preflight.dependency_packages) == 15
            assert len(preflight.inventory.wheels) == 16
            paths = tuple(sorted(preparation.bootstrap_session.wheel_root.glob('*.whl'))) + tuple(sorted(preparation.dependency_session.wheel_root.glob('*.whl')))
            assert len(paths) == 16
            wheels = tuple(((path, VerifiedWheel(filename=path.name, identity=parse_wheel_filename(path.name), size=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())) for path in paths))
            expected = {(item.filename, item.sha256) for item in preflight.inventory.wheels}
            actual = {(wheel.filename, wheel.sha256) for path, wheel in wheels}
            assert actual == expected
            assert len(actual) == 16
            for path, wheel in wheels:
                assert path.is_file()
                assert not path.is_symlink()
                print('VERIFIED WHEEL:', wheel.filename, wheel.sha256)
            print('Originales Paketinventar: 15/15 OK')
            print('Starte echte isolierte Offline-Installation')
            execution.execute_verified_installation(preparation.preflight, preparation.bootstrap_session, preparation.dependency_session, wheels, confirmed=True, live_preparation=preparation, local_backend_sha256='523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6')
            pytest.fail('Execution continued after checkpoint.')
    causes = []
    cause = failure.value
    while cause is not None:
        causes.append(cause)
        cause = cause.__cause__
    assert any((type(item) is CheckpointStop and str(item) == f'Intentional local checkpoint stop: {stop_at}' for item in causes)), causes
    assert len(checks) == stop_at

    assert tuple(phases) == expected_phases[:len(phases)]
    assert tuple(completed) == expected_phases[:len(completed)]
    assert len(completed) <= len(phases)
    assert len(postchecks) <= 1
    assert len(validations) <= 2

    if stop_at <= 16:
        assert not phases
        assert not completed
        assert not postchecks
        assert not validations

    if stop_at == 64:
        assert tuple(phases) == expected_phases
        assert tuple(completed) == expected_phases
        assert len(postchecks) == 1
        assert len(validations) == 2

    print("OBSERVED PHASES:", phases)
    print("COMPLETED PHASES:", completed)
    print("POSTCHECK COUNT:", len(postchecks))
    print("RESULT VALIDATION COUNT:", len(validations))
    assert all((item is preparation for item in checks))
    persistent = inspect_transaction(control)
    assert persistent.state == ('aborted' if stop_at <= 16 else 'recovery_required')
    assert persistent.revision == (2 if stop_at <= 16 else 3 if stop_at <= 63 else 4)
    assert persistent.preparation_only is True
    assert persistent.transaction_id == initial.transaction_id
    assert persistent.execution_performed is False
    assert persistent.installation_authorized is False
    assert persistent.network_authorized is False

    print("Original transaction identity preserved: OK")
    print("Persistent authorization flags remain disabled: OK")

    assert not transaction._LIVE_PREPARATIONS
    assert not transaction._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_RESULTS
    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()

    with pytest.raises(transaction.TransactionIntegrationError):
        transaction.verify_live_preparation(preparation)

    print("Private bootstrap session removed: OK")
    print("Private dependency session removed: OK")
    print("Expired preparation rejected: OK")

    with runtime_instance_lock(runtime, create=False):
        pass
    print('Exact checkpoint interruption: OK')
    print('Persistent recovery state: OK')
    print('Execution registries cleared: OK')
    print('Runtime reservation released: OK')


def test_actual_local_result_registration(bundled_local_transaction_arguments, tmp_path, monkeypatch):
    """Real isolated installation of the complete bundled inventory."""
    import hashlib
    from installer import execution_integration as execution
    from installer import transaction_integration as integration
    from installer.wheel_storage import VerifiedWheel, parse_wheel_filename
    from app.core.instance_lock import runtime_instance_lock
    arguments = dict(bundled_local_transaction_arguments)
    program = arguments['program_root']
    control = arguments['transaction_control']
    runtime = arguments['runtime_root']
    for key in ('program_root', 'bootstrap_source', 'dependency_source', 'transaction_control', 'bootstrap_control', 'dependency_control', 'runtime_root'):
        directory = arguments[key]
        assert directory.resolve().is_relative_to(tmp_path.resolve()), key
    assert not tuple((program / '.venv').rglob('*.dist-info'))
    backend_digest = '523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6'
    print('Temporaeres Testprogramm:', program)
    print('Temporaere Laufzeit:', runtime)
    print('Keine produktive Installation: OK')
    with prepare_verified_transaction(**arguments, operation='install') as preparation:
        preflight = preparation.preflight
        initial = inspect_transaction(control)
        assert initial.state == 'preflight_verified'
        assert initial.revision == 1
        assert integration.verify_live_preparation(preparation) is preparation
        assert preflight.bootstrap_packages == ('pip',)
        assert len(preflight.dependency_packages) == 15
        assert len(preflight.inventory.wheels) == 16
        paths = tuple(sorted(preparation.bootstrap_session.wheel_root.glob('*.whl'))) + tuple(sorted(preparation.dependency_session.wheel_root.glob('*.whl')))
        assert len(paths) == 16
        wheels = tuple(((path, VerifiedWheel(filename=path.name, identity=parse_wheel_filename(path.name), size=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())) for path in paths))
        expected = {(item.filename, item.sha256) for item in preflight.inventory.wheels}
        actual = {(wheel.filename, wheel.sha256) for path, wheel in wheels}
        assert actual == expected
        assert len(actual) == 16
        for path, wheel in wheels:
            assert path.is_file()
            assert not path.is_symlink()
            print('VERIFIED WHEEL:', wheel.filename, wheel.sha256)
        print('Originales Paketinventar: 15/15 OK')
        print('Starte echte isolierte Offline-Installation')
        import installer.supervised_execution_adapter as adapter

        observed_events = []

        def observe_original(module, function_name):
            original = getattr(module, function_name)

            def wrapper(*args, **kwargs):
                phase = kwargs.get("phase", "")
                observed_events.append(
                    (function_name, "BEGIN", phase)
                )

                value = original(*args, **kwargs)

                observed_events.append(
                    (function_name, "END", phase)
                )
                return value

            monkeypatch.setattr(
                module, function_name, wrapper
            )

        observe_original(
            adapter, "execute_supervised_phase"
        )
        observe_original(
            execution, "verify_installation_postcheck"
        )
        observe_original(
            execution, "_validate_execution_postcheck_binding"
        )
        observe_original(
            execution, "_register_live_execution_result"
        )

        registrations = []
        registration_attempts = []
        original_register = execution._register_live_execution_result

        def observe_registration(*args, **kwargs):
            before = inspect_transaction(control)
            assert before.state == 'execution_started'
            assert before.revision == 2
            assert before.transaction_id == preparation.transaction.transaction_id
            assert not execution._LIVE_EXECUTION_RESULTS
            assert not registration_attempts
            registration_attempts.append(True)
            value = original_register(*args, **kwargs)
            registered = execution._LIVE_EXECUTION_RESULTS.get(id(preparation))
            assert registered is not None
            assert registered[0] is preparation
            registered_result = registered[1]
            assert registered_result.postcheck.complete_inventory_verified is True
            assert registered_result.postcheck.generated_scripts_verified is True
            assert registered_result.postcheck.execution_verified is True
            registrations.append(registered_result)
            print('REAL RESULT REGISTRATION: OK')
            return value
        monkeypatch.setattr(execution, '_register_live_execution_result', observe_registration)
        result = execution.execute_verified_installation(preflight, preparation.bootstrap_session, preparation.dependency_session, wheels, confirmed=True, timeout=300, live_preparation=preparation, local_backend_sha256=backend_digest)
        assert len(registration_attempts) == 1
        assert len(registrations) == 1
        assert registrations[0] is result
        registered = execution._LIVE_EXECUTION_RESULTS.get(id(preparation))
        assert registered is not None
        assert registered[0] is preparation
        assert registered[1] is result
        current = inspect_transaction(control)
        assert current.state == 'execution_verified'
        assert current.revision == 3
        assert current.transaction_id == preparation.transaction.transaction_id
        print('ORIGINAL RESULT IDENTITY: OK')
        print('PERSISTENT REGISTRATION STATE: OK')
        assert result.completed_phases == ('offline_bootstrap', 'offline_dependencies', 'dependency_check', 'installation_postcheck')
        assert result.execution_performed is True
        assert result.installation_complete is False
        assert result.startup_authorized is False
        assert result.production_authorized is False
        evidence = result.postcheck
        for field in ('package_inventory_verified', 'unchanged_wheel_files_verified', 'site_packages_paths_verified', 'complete_inventory_verified', 'generated_scripts_verified', 'execution_verified'):
            assert getattr(evidence, field) is True, field
            print('VERIFIED:', field)
        for field in ('release_authentication_verified', 'installation_complete', 'startup_authorized', 'production_authorized'):
            assert getattr(evidence, field) is False, field
        assert evidence.expected_files
        assert evidence.generated_script_records
        assert evidence.environment_path_inventory
        assert evidence.program_root == program
        assert evidence.environment_root == program / '.venv'
        print('Verifizierte Dateien:', len(evidence.expected_files))
        print('Verifizierte Skripte:', len(evidence.generated_script_records))
        for path, wheel in wheels:
            assert hashlib.sha256(path.read_bytes()).hexdigest() == wheel.sha256
        print('Wheel-Integritaet nach Installation: OK')
        assert execution.require_live_execution_result(preparation, result) is result
        verified = inspect_transaction(control)
        assert verified.state == 'execution_verified'
        assert verified.revision == 3
        assert verified.transaction_id == initial.transaction_id
        assert verified.installation_authorized is False
        assert verified.network_authorized is False
        print('Echte Offline-Installation abgeschlossen: OK')
        print('Persistente Ausfuehrungsevidenz: OK')
    final = inspect_transaction(control)
    assert final.state == 'recovery_required'
    assert final.revision == 4
    assert final.transaction_id == initial.transaction_id
    assert final.installation_authorized is False
    assert final.network_authorized is False
    assert final.execution_performed is False
    assert not preparation.bootstrap_session_root.exists()
    assert not preparation.dependency_session_root.exists()
    assert not integration._LIVE_PREPARATIONS
    assert not integration._LIVE_STATE_ADVANCERS
    assert not execution._LIVE_EXECUTION_ATTEMPTS
    assert not execution._LIVE_EXECUTION_RESULTS
    with runtime_instance_lock(runtime, create=False):
        pass
    print('Unabhaengige Abschlusspruefung: OK')
    print('Private Sessions bereinigt: OK')
    print('Laufzeitreservierung freigegeben: OK')
    print('Keine Produktionsautorisierung: OK')

    expected_events = []

    def expect_pair(function_name, phase=""):
        expected_events.extend((
            (function_name, "BEGIN", phase),
            (function_name, "END", phase),
        ))

    for phase in (
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    ):
        expect_pair("execute_supervised_phase", phase)

    expect_pair("verify_installation_postcheck")
    expect_pair("_validate_execution_postcheck_binding")

    expected_events.append(
        ("_register_live_execution_result", "BEGIN", "")
    )

    expect_pair("_validate_execution_postcheck_binding")

    expected_events.append(
        ("_register_live_execution_result", "END", "")
    )

    for _ in range(5):
        expect_pair("_validate_execution_postcheck_binding")

    expect_pair("verify_installation_postcheck")
    expect_pair("_validate_execution_postcheck_binding")

    assert len(expected_events) == 28
    assert observed_events == expected_events

    print("EXACT REGISTRATION SEQUENCE: 28/28 OK")

    for index, event in enumerate(observed_events, 1):
        print(index, *event)




@pytest.mark.parametrize(
    "missing_field",
    (
        "complete_inventory_verified",
        "generated_scripts_verified",
    ),
)
def test_incomplete_local_execution_evidence_rejected(
    tmp_path, missing_field
):
    from dataclasses import replace
    import installer.execution_integration as execution
    from installer.installed_packages import (
        compare_installed_packages,
    )
    from installer.installed_file_integrity import (
        InstalledFileVerification,
    )

    # Synthetic negative-test evidence only.
    # No installation or authorization is performed.
    postcheck = execution.InstallationPostcheck(
        program_root=tmp_path,
        environment_root=tmp_path / ".venv",
        dependency_lock_sha256="1" * 64,
        packages=compare_installed_packages(
            (("pip", "25.1.1"),),
            (("pip", "25.1.1"),),
        ),
        files=InstalledFileVerification(
            verified_files=1,
            verified_bytes=10,
        ),
        complete_inventory_verified=True,
        generated_scripts_verified=True,
    )

    incomplete = replace(
        postcheck,
        **{missing_field: False},
    )

    phases = (
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    )

    registry_before = dict(
        execution._LIVE_EXECUTION_RESULTS
    )

    with pytest.raises(
        execution.ExecutionIntegrationError,
        match="^Incomplete execution evidence: "
        + missing_field + "$",
    ):
        execution._bind_completed_phase_evidence(
            incomplete, phases
        )

    assert getattr(incomplete, missing_field) is False
    assert incomplete.execution_verified is False
    assert incomplete.installation_complete is False
    assert incomplete.startup_authorized is False
    assert incomplete.production_authorized is False

    assert execution._LIVE_EXECUTION_RESULTS == registry_before

    print("Missing evidence rejected:", missing_field)
    print("No authorization granted: OK")
    print("Execution registry unchanged: OK")
