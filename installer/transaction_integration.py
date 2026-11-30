"""Bind installation preflight to preparation transactions."""

from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from installer.installation_transaction import (
    TransactionState,
    preparation_transaction,
)

from installer.installation_preflight import (
    InstallationPreflight,
    verify_installation_preflight,
)

from installer.bootstrap_session import (
    PreparedBootstrapSession,
    prepare_bootstrap_session,
)

from installer.installation_session import (
    PreparedInstallationSession,
    prepare_installation_session,
)


class TransactionIntegrationError(ValueError):
    """Invalid combined preparation transaction."""


@dataclass(frozen=True)
class VerifiedPreparation:
    transaction: TransactionState
    preflight: InstallationPreflight
    bootstrap_session_root: Path
    dependency_session_root: Path
    bootstrap_session: PreparedBootstrapSession | None = None
    dependency_session: PreparedInstallationSession | None = None
    offline_simulated_phases: tuple[str, ...] = ()
    preflight_bound: bool = True
    preparation_only: bool = True
    installation_authorized: bool = False
    network_authorized: bool = False
    execution_performed: bool = False


def _validate_paths(paths):
    for path in paths:
        if (
            not isinstance(path, Path)
            or not path.is_absolute()
            or path == Path("/")
            or ".." in path.parts
            or path.resolve() != path
        ):
            raise TransactionIntegrationError(
                "Invalid transaction path."
            )

    for index, first in enumerate(paths):
        for second in paths[index + 1:]:
            if (
                first == second
                or first in second.parents
                or second in first.parents
            ):
                raise TransactionIntegrationError(
                    "Transaction paths overlap."
                )


def _validate_preflight(result):
    if not isinstance(
        result, InstallationPreflight
    ):
        raise TransactionIntegrationError(
            "Verified installation preflight required."
        )

    for field in (
        "shared_environment_verified",
        "dependency_snapshot_verified",
        "combined_destinations_verified",
        "combined_entry_points_verified",
    ):
        if getattr(result, field) is not True:
            raise TransactionIntegrationError(
                "Incomplete installation preflight."
            )

    for field in (
        "bootstrap_authorized",
        "installation_authorized",
        "network_authorized",
        "execution_performed",
    ):
        if getattr(result, field) is not False:
            raise TransactionIntegrationError(
                "Unexpected preflight authorization."
            )


@contextmanager
def prepare_verified_transaction(
    program_root,
    bootstrap_source,
    dependency_source,
    transaction_control,
    bootstrap_control,
    dependency_control,
    lock_document,
    *,
    operation="install",
    system_owned=True,
    simulate_offline=False,
    runtime_root=None,
):
    """Prepare and verify both sessions under one outer lock.

    No installation, download or command execution is allowed.
    """

    if (
        not isinstance(operation, str)
        or operation not in {"install", "update"}
        or type(system_owned) is not bool
        or type(simulate_offline) is not bool
        or not isinstance(lock_document, bytes)
        or not lock_document
    ):
        raise TransactionIntegrationError(
            "Invalid preparation parameters."
        )

    _validate_paths((
        program_root,
        bootstrap_source,
        dependency_source,
        transaction_control,
        bootstrap_control,
        dependency_control,
    ))

    from contextlib import nullcontext

    from installer.shared_runtime_reservation import (
        shared_runtime_reservation,
    )

    from installer.execution_integration import (
        _capture_reserved_execution_binding,
        _verify_reserved_execution_binding,
        _verify_execution_runtime_reservation,
    )

    if runtime_root is not None:
        if operation != "install" or simulate_offline:
            raise TransactionIntegrationError(
                "Protected runtime mode requires installation preparation."
            )

        _validate_paths((
            program_root,
            bootstrap_source,
            dependency_source,
            transaction_control,
            bootstrap_control,
            dependency_control,
            runtime_root,
        ))

    reservation_context = (
        nullcontext(None)
        if runtime_root is None
        else shared_runtime_reservation(runtime_root)
    )

    with reservation_context as reservation, preparation_transaction(
        transaction_control,
        operation,
    ) as transaction:

        with prepare_bootstrap_session(
            program_root,
            bootstrap_source,
            bootstrap_control,
            system_owned=system_owned,
        ) as bootstrap:

            with prepare_installation_session(
                program_root,
                dependency_source,
                dependency_control,
                lock_document,
            ) as dependencies:

                result = verify_installation_preflight(
                    bootstrap,
                    dependencies,
                )

                _validate_preflight(result)

                if result.program_root != program_root:
                    raise TransactionIntegrationError(
                        "Preflight program root mismatch."
                    )

                transaction.transition(
                    "preflight_verified"
                )

                expected_state = transaction.state
                binding = None

                if reservation is not None:
                    transaction.verify_identity(
                        transaction_control,
                        expected_state,
                    )

                    binding = _capture_reserved_execution_binding(
                        bootstrap,
                        dependencies,
                        runtime_root,
                        reservation,
                    )

                def advance_protected_preparation(target):
                    nonlocal expected_state

                    if reservation is None:
                        raise TransactionIntegrationError(
                            "Protected preparation required."
                        )

                    verify_protected_preparation()

                    updated = transaction.transition_verified(
                        transaction_control,
                        expected_state,
                        target,
                    )

                    expected_state = updated

                    verify_protected_preparation()

                    return updated

                def verify_protected_preparation():
                    if reservation is None:
                        return

                    transaction.verify_identity(
                        transaction_control,
                        expected_state,
                    )

                    actual = _verify_reserved_execution_binding(
                        bootstrap,
                        dependencies,
                        runtime_root,
                        reservation,
                        binding,
                    )

                    if actual is not binding:
                        raise TransactionIntegrationError(
                            "Original preparation binding required."
                        )

                    transaction.verify_identity(
                        transaction_control,
                        expected_state,
                    )

                verify_protected_preparation()

                preparation = VerifiedPreparation(
                    transaction=transaction.state,
                    preflight=result,
                    bootstrap_session_root=bootstrap.root,
                    dependency_session_root=dependencies.root,
                    bootstrap_session=bootstrap,
                    dependency_session=dependencies,
                )

                if simulate_offline:
                    preparation = _simulate_preparation(preparation)

                if reservation is None:
                    yield preparation
                else:
                    import os
                    import threading

                    owner = (
                        os.getpid(),
                        threading.get_ident(),
                    )

                    key = id(preparation)

                    if key in _LIVE_PREPARATIONS:
                        raise TransactionIntegrationError(
                            "Preparation already registered."
                        )

                    def access_original_reservation():
                        verify_protected_preparation()

                        _verify_execution_runtime_reservation(
                            runtime_root,
                            reservation,
                        )

                        verify_protected_preparation()

                        return runtime_root, reservation

                    def verify_completed_preparation(
                        capability,
                        process_reservation,
                        persisted,
                    ):
                        from installer.execution_integration import (
                            _verify_completed_reserved_execution_binding,
                        )

                        transaction.verify_identity(
                            transaction_control,
                            expected_state,
                        )

                        actual = _verify_completed_reserved_execution_binding(
                            bootstrap,
                            dependencies,
                            runtime_root,
                            reservation,
                            binding,
                            preparation=preparation,
                            capability=capability,
                            process_reservation=process_reservation,
                            persisted=persisted,
                        )

                        if actual is not binding:
                            raise TransactionIntegrationError(
                                "Original preparation binding required."
                            )

                        transaction.verify_identity(
                            transaction_control,
                            expected_state,
                        )

                    entry = (
                        preparation,
                        owner,
                        verify_protected_preparation,
                        access_original_reservation,
                    )

                    _LIVE_STATE_ADVANCERS[key] = (
                        preparation,
                        advance_protected_preparation,
                    )

                    _LIVE_PREPARATIONS[key] = entry

                    try:
                        if key in _LIVE_COMPLETION_VERIFIERS:
                            raise TransactionIntegrationError(
                                "Completion verifier already registered."
                            )

                        _LIVE_COMPLETION_VERIFIERS[key] = (
                            entry,
                            verify_completed_preparation,
                        )
                        verify_live_preparation(preparation)

                        yield preparation

                        verify_live_preparation(preparation)

                        from installer.execution_integration import (
                            _require_execution_attempt_complete,
                        )

                        _require_execution_attempt_complete(
                            preparation,
                        )

                        if expected_state.state == "execution_verified":

                            from installer.execution_integration import (
                                _verify_completed_execution,
                            )

                            _verify_completed_execution(
                                preparation,
                            )

                            verify_live_preparation(
                                preparation,
                            )

                        elif expected_state.state != "preflight_verified":
                            raise TransactionIntegrationError(
                                "Incomplete persistent execution."
                            )

                    finally:
                        completion_entry = _LIVE_COMPLETION_VERIFIERS.get(key)

                        if (
                            completion_entry is not None
                            and completion_entry[0] is entry
                            and completion_entry[1] is verify_completed_preparation
                        ):
                            _LIVE_COMPLETION_VERIFIERS.pop(key, None)

                        try:
                            from installer.execution_integration import (
                                _discard_live_execution_result,
                            )

                            from installer.execution_integration import (
                                _discard_live_execution_attempt,
                            )

                            try:
                                _discard_live_execution_result(
                                    preparation,
                                )
                            finally:
                                _discard_live_execution_attempt(
                                    preparation,
                                )
                        finally:
                            _LIVE_STATE_ADVANCERS.pop(key, None)
                            _LIVE_PREPARATIONS.pop(key, None)

                verify_protected_preparation()

                if expected_state.state == "preflight_verified":

                    final = verify_installation_preflight(
                        bootstrap,
                        dependencies,
                    )

                    _validate_preflight(final)

                    if final != result:
                        raise TransactionIntegrationError(
                            "Preparation changed before completion."
                        )

                elif (
                    reservation is None
                    or expected_state.state != "execution_verified"
                ):
                    raise TransactionIntegrationError(
                        "Unexpected final verification state."
                    )

                verify_protected_preparation()

        if reservation is not None:
            transaction.verify_identity(
                transaction_control,
                expected_state,
            )

            _verify_execution_runtime_reservation(
                runtime_root,
                reservation,
            )

            if bootstrap.root.exists() or dependencies.root.exists():
                raise TransactionIntegrationError(
                    "Private preparation cleanup incomplete."
                )

        # Publish completion only after both temporary
        # sessions have exited successfully.

        if expected_state.state == "preflight_verified":
            transaction.transition(
                "preparation_complete"
            )
        elif expected_state.state != "execution_verified":
            raise TransactionIntegrationError(
                "Unexpected preparation completion state."
            )


def _simulate_preparation(preparation):
    """Exercise offline phases while both sessions remain active."""

    from installer.offline_execution import (
        OfflineExecutionResult,
        simulate_offline_execution,
    )

    result = simulate_offline_execution(
        preparation,
        confirmed=True,
    )

    if (
        not isinstance(result, OfflineExecutionResult)
        or result.simulated is not True
        or result.execution_performed is not False
        or result.dependencies_verified is not False
        or result.installation_complete is not False
        or result.production_authorized is not False
        or result.completed_phases != (
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
        )
    ):
        raise TransactionIntegrationError(
            "Invalid offline simulation result."
        )

    return replace(
        preparation,
        offline_simulated_phases=result.completed_phases,
    )


# Process-local registry of active protected preparations.
# Registry membership is not production authorization.

_LIVE_PREPARATIONS = {}


def verify_live_preparation(preparation):
    """Verify the original active protected preparation.

    No new reservation, transaction or snapshot is created.
    """

    import os
    import threading

    if type(preparation) is not VerifiedPreparation:
        raise TransactionIntegrationError(
            "Exact verified preparation required."
        )

    key = id(preparation)
    entry = _LIVE_PREPARATIONS.get(key)

    if (
        entry is None
        or entry[0] is not preparation
        or entry[1] != (
            os.getpid(),
            threading.get_ident(),
        )
    ):
        raise TransactionIntegrationError(
            "Original live preparation required."
        )

    if (
        preparation.preflight_bound is not True
        or preparation.preparation_only is not True
        or preparation.installation_authorized is not False
        or preparation.network_authorized is not False
        or preparation.execution_performed is not False
    ):
        raise TransactionIntegrationError(
            "Invalid live preparation state."
        )

    entry[2]()

    if _LIVE_PREPARATIONS.get(key) is not entry:
        raise TransactionIntegrationError(
            "Live preparation registration changed."
        )

    return preparation


# Controller-owned transition callbacks.
# These borrow the existing transaction and reservation.

_LIVE_STATE_ADVANCERS = {}


def _advance_live_execution_state(preparation, target):
    """Advance only the original active preparation journal.

    This is an internal state operation, not authorization.
    """

    actual = verify_live_preparation(preparation)

    if actual is not preparation:
        raise TransactionIntegrationError(
            "Original live preparation required."
        )

    key = id(preparation)
    entry = _LIVE_STATE_ADVANCERS.get(key)

    if entry is None or entry[0] is not preparation:
        raise TransactionIntegrationError(
            "Original state advancement binding required."
        )

    updated = entry[1](target)

    if _LIVE_STATE_ADVANCERS.get(key) is not entry:
        raise TransactionIntegrationError(
            "State advancement binding changed."
        )

    if verify_live_preparation(preparation) is not preparation:
        raise TransactionIntegrationError(
            "Live preparation changed during transition."
        )

    return updated


def _require_live_runtime_reservation(preparation):
    """Access the original controller-owned runtime reservation.

    The returned reservation remains bound to the active
    preparation context. This function grants no execution,
    process termination or production authorization.
    """

    if verify_live_preparation(preparation) is not preparation:
        raise TransactionIntegrationError(
            "Original live preparation required."
        )

    key = id(preparation)
    entry = _LIVE_PREPARATIONS.get(key)

    if (
        type(entry) is not tuple
        or len(entry) != 4
        or entry[0] is not preparation
        or not callable(entry[3])
    ):
        raise TransactionIntegrationError(
            "Original runtime reservation binding required."
        )

    binding = entry[3]()

    if (
        type(binding) is not tuple
        or len(binding) != 2
    ):
        raise TransactionIntegrationError(
            "Invalid live runtime reservation binding."
        )

    runtime_root, reservation = binding

    from installer.execution_integration import (
        _verify_execution_runtime_reservation,
    )

    _verify_execution_runtime_reservation(
        runtime_root,
        reservation,
    )

    if verify_live_preparation(preparation) is not preparation:
        raise TransactionIntegrationError(
            "Live preparation changed during reservation access."
        )

    if _LIVE_PREPARATIONS.get(key) is not entry:
        raise TransactionIntegrationError(
            "Live runtime reservation registration changed."
        )

    return binding


# Completion-specific evidence verification.
# Does not authorize execution or publication.
_LIVE_COMPLETION_VERIFIERS = {}


def verify_live_completed_preparation(
    preparation,
    capability,
    process_reservation,
    persisted,
):
    """Verify the original live preparation with its own completion."""

    import os
    import threading

    if type(preparation) is not VerifiedPreparation:
        raise TransactionIntegrationError(
            "Exact verified preparation required."
        )

    key = id(preparation)
    entry = _LIVE_PREPARATIONS.get(key)
    completion_entry = _LIVE_COMPLETION_VERIFIERS.get(key)

    if (
        entry is None
        or entry[0] is not preparation
        or entry[1] != (
            os.getpid(),
            threading.get_ident(),
        )
        or completion_entry is None
        or completion_entry[0] is not entry
    ):
        raise TransactionIntegrationError(
            "Original live completion preparation required."
        )

    if (
        preparation.preflight_bound is not True
        or preparation.preparation_only is not True
        or preparation.installation_authorized is not False
        or preparation.network_authorized is not False
        or preparation.execution_performed is not False
    ):
        raise TransactionIntegrationError(
            "Invalid live preparation state."
        )

    completion_entry[1](
        capability,
        process_reservation,
        persisted,
    )

    if (
        _LIVE_PREPARATIONS.get(key) is not entry
        or _LIVE_COMPLETION_VERIFIERS.get(key) is not completion_entry
    ):
        raise TransactionIntegrationError(
            "Live completion registration changed."
        )

    return preparation


@__import__("contextlib").contextmanager
def prepare_bundled_transaction(
    program_root,
    bundle_root,
    transaction_root,
    bootstrap_control_root,
    dependency_control_root,
    *,
    operation="install",
    runtime_root=None,
):
    """Prepare bundled offline packages without authorizing execution."""
    import hashlib
    import json
    import shutil
    import tempfile
    from pathlib import Path

    program = Path(program_root)
    bundle = Path(bundle_root)

    if program.is_symlink() or bundle.is_symlink():
        raise ValueError("Unsafe application directory.")

    program = program.resolve(strict=True)
    bundle = bundle.resolve(strict=True)

    resources = bundle / "app/resources"
    lock_path = resources / "installer_dependency.lock"
    inventory_path = resources / "installer_wheel_inventory.json"

    wheel_source = resources / "installer_wheels"
    bootstrap_source = resources / "installer_bootstrap_wheels"

    for path in (
        bundle / "app",
        resources,
        lock_path,
        inventory_path,
        wheel_source,
        bootstrap_source,
    ):
        if path.is_symlink():
            raise ValueError("Unsafe bundled package path.")

    lock = lock_path.read_bytes()

    if hashlib.sha256(lock).hexdigest() != (
        "5bdbf5a46b9b48065fdd98079df58c709"
        "02e84b0920f410b0786ed30b301d85e"
    ):
        raise ValueError("Bundled dependency lock changed.")

    inventory_raw = inventory_path.read_bytes()

    if hashlib.sha256(inventory_raw).hexdigest() != (
        "72a492f16f78abc7b8c94296309c347079"
        "aa6d8c2dbcbc3d2657f89b0c150532"
    ):
        raise ValueError("Bundled wheel inventory changed.")

    inventory = json.loads(inventory_raw)

    records = inventory["wheels"]

    if len(records) != 14:
        raise ValueError("Incomplete bundled package set.")

    expected = {}

    for record in records:
        filename = record["filename"]

        if (
            Path(filename).name != filename
            or not filename.endswith(".whl")
            or filename in expected
        ):
            raise ValueError("Invalid bundled wheel name.")

        expected[filename] = record["sha256"]

    bootstrap_expected = {
        "pip-25.1.1-py3-none-any.whl":
            "2b5bcfb34fdd1ec0c864cb9029e69831"
            "cf95a02570382ca56b62bef08c1cbf1d",
    }

    def stage(source, destination, hashes):
        if not source.is_dir():
            raise ValueError("Bundled wheel directory missing.")

        if {p.name for p in source.iterdir()} != set(hashes):
            raise ValueError("Unexpected bundled wheel inventory.")

        destination.mkdir(mode=0o700)

        for filename, digest in sorted(hashes.items()):
            path = source / filename

            if path.is_symlink() or not path.is_file():
                raise ValueError("Unsafe bundled wheel.")

            target = destination / filename

            with path.open("rb") as reader:
                with target.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)

            target.chmod(0o600)

            measured = hashlib.sha256()

            with target.open("rb") as stream:
                for chunk in iter(
                    lambda: stream.read(1024**2),
                    b"",
                ):
                    measured.update(chunk)

            if measured.hexdigest() != digest:
                raise ValueError("Bundled wheel checksum mismatch.")

    with tempfile.TemporaryDirectory(
        prefix="speedy-bundled-packages-",
        dir=Path.home(),
    ) as temporary:

        private_root = Path(temporary)

        dependencies = private_root / "dependencies"
        bootstrap = private_root / "bootstrap"

        stage(wheel_source, dependencies, expected)
        stage(bootstrap_source, bootstrap, bootstrap_expected)

        with prepare_verified_transaction(
            program,
            bootstrap,
            dependencies,
            transaction_root,
            bootstrap_control_root,
            dependency_control_root,
            lock,
            operation=operation,
            system_owned=False,
            simulate_offline=False,
            runtime_root=runtime_root,
        ) as prepared:

            if (
                prepared.installation_authorized is not False
                or prepared.network_authorized is not False
                or prepared.execution_performed is not False
            ):
                raise ValueError("Unexpected execution authorization.")

            yield prepared
