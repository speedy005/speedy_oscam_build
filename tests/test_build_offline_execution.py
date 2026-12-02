"""Offline execution orchestration regression."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import installer.offline_execution as execution

from installer.transaction_integration import (
    VerifiedPreparation,
)


@pytest.fixture
def preparation(monkeypatch, tmp_path):
    python = tmp_path / "program/.venv/bin/python"

    bootstrap_root = tmp_path / "bootstrap"
    dependency_root = tmp_path / "dependencies"

    bootstrap = SimpleNamespace(root=bootstrap_root)

    plan = SimpleNamespace(
        interpreter=python,
        installation_command=(
            str(python), "-I", "-m", "pip", "install",
            "--no-index", "--no-deps", "--require-hashes",
        ),
        verification_command=(
            str(python), "-I", "-m", "pip", "check",
        ),
        offline_only=True,
        hashes_required=True,
        binary_packages_only=True,
        installation_authorized=False,
        network_authorized=False,
        execution_performed=False,
    )

    dependencies = SimpleNamespace(
        root=dependency_root,
        plan=plan,
    )

    preflight = SimpleNamespace(
        bootstrap=SimpleNamespace(
            command=(
                str(python), "-I", "-S", "-c",
                "bootstrap", "--no-index", "--no-deps",
            ),
        ),
    )

    monkeypatch.setattr(
        execution,
        "_validate_preflight",
        lambda result: None,
    )

    monkeypatch.setattr(
        execution,
        "verify_installation_preflight",
        lambda *args: preflight,
    )

    return VerifiedPreparation(
        transaction=None,
        preflight=preflight,
        bootstrap_session_root=bootstrap_root,
        dependency_session_root=dependency_root,
        bootstrap_session=bootstrap,
        dependency_session=dependencies,
    )


def simulate(preparation, **kwargs):
    return execution.simulate_offline_execution(
        preparation,
        confirmed=True,
        **kwargs,
    )


def test_complete_simulation(preparation):
    result = simulate(preparation)

    assert result.completed_phases == (
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    )

    assert result.simulated
    assert not result.execution_performed
    assert not result.dependencies_verified
    assert not result.installation_complete
    assert not result.production_authorized


@pytest.mark.parametrize(
    "phase",
    [
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    ],
)
def test_simulated_failure(preparation, phase):
    with pytest.raises(
        execution.OfflineExecutionError,
        match="Simulated failure",
    ):
        simulate(preparation, fail_phase=phase)


def test_confirmation_required(preparation):
    with pytest.raises(execution.OfflineExecutionError):
        execution.simulate_offline_execution(preparation)


def test_invalid_preparation():
    with pytest.raises(execution.OfflineExecutionError):
        simulate(None)


@pytest.mark.parametrize(
    "field",
    ["bootstrap_session", "dependency_session"],
)
def test_missing_session(preparation, field):
    with pytest.raises(execution.OfflineExecutionError):
        simulate(replace(preparation, **{field: None}))


def test_session_mismatch(preparation):
    with pytest.raises(execution.OfflineExecutionError):
        simulate(
            replace(
                preparation,
                bootstrap_session_root=Path("/invalid"),
            )
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("preparation_only", False),
        ("installation_authorized", True),
        ("network_authorized", True),
        ("execution_performed", True),
    ],
)
def test_invalid_authorization(preparation, field, value):
    with pytest.raises(execution.OfflineExecutionError):
        simulate(replace(preparation, **{field: value}))


@pytest.mark.parametrize(
    "option",
    ["--no-index", "--no-deps", "--require-hashes"],
)
def test_missing_dependency_option(preparation, option):
    plan = preparation.dependency_session.plan

    plan.installation_command = tuple(
        argument
        for argument in plan.installation_command
        if argument != option
    )

    with pytest.raises(execution.OfflineExecutionError):
        simulate(preparation)


def test_changed_preflight(preparation, monkeypatch):
    monkeypatch.setattr(
        execution,
        "verify_installation_preflight",
        lambda *args: None,
    )

    with pytest.raises(
        execution.OfflineExecutionError,
        match="preflight changed",
    ):
        simulate(preparation)


def test_wrong_interpreter(preparation):
    preparation.dependency_session.plan.verification_command = (
        "/usr/bin/python",
        "-m",
        "pip",
        "check",
    )

    with pytest.raises(execution.OfflineExecutionError):
        simulate(preparation)


def test_unknown_failure_phase(preparation):
    with pytest.raises(execution.OfflineExecutionError):
        simulate(preparation, fail_phase="unknown")


def test_transaction_simulation_binding(preparation):
    from installer.transaction_integration import (
        _simulate_preparation,
    )

    result = _simulate_preparation(preparation)

    assert result.offline_simulated_phases == (
        "offline_bootstrap",
        "offline_dependencies",
        "dependency_check",
    )

    assert result.bootstrap_session is preparation.bootstrap_session
    assert result.dependency_session is preparation.dependency_session
    assert result.preparation_only
    assert not result.installation_authorized
    assert not result.network_authorized
    assert not result.execution_performed

    assert preparation.offline_simulated_phases == ()


@pytest.mark.parametrize(
    "field,value",
    [
        ("simulated", False),
        ("execution_performed", True),
        ("dependencies_verified", True),
        ("installation_complete", True),
        ("production_authorized", True),
        ("completed_phases", ()),
    ],
)
def test_transaction_rejects_invalid_simulation(
    preparation, monkeypatch, field, value
):
    from installer.transaction_integration import (
        TransactionIntegrationError,
        _simulate_preparation,
    )

    result = execution.OfflineExecutionResult(
        completed_phases=(
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
        ),
    )

    result = replace(result, **{field: value})

    monkeypatch.setattr(
        execution,
        "simulate_offline_execution",
        lambda *args, **kwargs: result,
    )

    with pytest.raises(TransactionIntegrationError):
        _simulate_preparation(preparation)

    assert preparation.offline_simulated_phases == ()


def test_transaction_simulation_failure(
    preparation, monkeypatch
):
    from installer.transaction_integration import (
        _simulate_preparation,
    )

    def fail(*args, **kwargs):
        raise execution.OfflineExecutionError(
            "Simulated transaction failure."
        )

    monkeypatch.setattr(
        execution,
        "simulate_offline_execution",
        fail,
    )

    with pytest.raises(execution.OfflineExecutionError):
        _simulate_preparation(preparation)

    assert preparation.offline_simulated_phases == ()


@pytest.fixture
def execution_preflight():
    from installer.installation_preflight import (
        InstallationPreflight,
    )

    return InstallationPreflight(
        program_root=Path("/test/speedy_oscam_build"),
        bootstrap=None,
        inventory=None,
        entry_points=None,
        dependency_lock_sha256="0" * 64,
        bootstrap_packages=("pip",),
        dependency_packages=("fixture",),
    )


def test_default_preflight_blocks_execution(
    execution_preflight
):
    blockers = execution.execution_blockers(
        execution_preflight
    )

    assert blockers == (
        "release_authentication_verified",
        "runtime_scheme_verified",
        "filesystem_isolation_verified",
        "network_isolation_verified",
        "generated_script_contents_verified",
        "bootstrap_authorized",
        "installation_authorized",
    )

    with pytest.raises(
        execution.OfflineExecutionError,
        match="Execution blocked",
    ):
        execution.require_execution_authorization(
            execution_preflight
        )


@pytest.mark.parametrize(
    "field",
    execution.EXECUTION_REQUIREMENTS,
)
def test_missing_execution_requirement(
    execution_preflight, field
):
    complete = replace(
        execution_preflight,
        **{
            name: True
            for name in execution.EXECUTION_REQUIREMENTS
        },
    )

    incomplete = replace(
        complete,
        **{field: False},
    )

    assert execution.execution_blockers(
        incomplete
    ) == (field,)

    with pytest.raises(
        execution.OfflineExecutionError
    ):
        execution.require_execution_authorization(
            incomplete
        )


def test_network_authorization_rejected(
    execution_preflight
):
    result = replace(
        execution_preflight,
        network_authorized=True,
    )

    assert "network_must_remain_disabled" in (
        execution.execution_blockers(result)
    )


def test_repeated_execution_rejected(
    execution_preflight
):
    result = replace(
        execution_preflight,
        execution_performed=True,
    )

    assert "execution_already_performed" in (
        execution.execution_blockers(result)
    )


def test_invalid_execution_preflight():
    with pytest.raises(
        execution.OfflineExecutionError
    ):
        execution.execution_blockers(None)


def test_static_flags_cannot_authorize_execution(
    execution_preflight
):
    complete = replace(
        execution_preflight,
        **{
            name: True
            for name in execution.EXECUTION_REQUIREMENTS
        },
    )

    assert execution.execution_blockers(complete) == ()

    with pytest.raises(
        execution.OfflineExecutionError,
        match="capability unavailable",
    ):
        execution.require_execution_authorization(
            complete
        )
