"""Fail-closed execution integration regression."""

from dataclasses import replace
from pathlib import Path

import pytest

from installer import execution_integration as integration

from installer.installation_preflight import (
    InstallationPreflight,
)

from installer.offline_execution import (
    OfflineExecutionError,
    EXECUTION_REQUIREMENTS,
)


@pytest.fixture(autouse=True)
def prohibit_execution(monkeypatch):
    def prohibited(*args, **kwargs):
        pytest.fail(
            "Execution must remain unavailable."
        )

    monkeypatch.setattr(
        integration,
        "run_installer_process",
        prohibited,
    )

    monkeypatch.setattr(
        integration,
        "verify_installation_preflight",
        prohibited,
    )

    monkeypatch.setattr(
        integration,
        "verify_installation_postcheck",
        prohibited,
    )


@pytest.fixture
def preflight():
    return InstallationPreflight(
        program_root=Path("/test/speedy_oscam_build"),
        bootstrap=None,
        inventory=None,
        entry_points=None,
        dependency_lock_sha256="0" * 64,
        bootstrap_packages=("pip",),
        dependency_packages=("fixture",),
    )


@pytest.mark.parametrize(
    "confirmation",
    [False, None, 1, "yes"],
)
def test_confirmation_required(
    preflight, confirmation
):
    with pytest.raises(
        integration.ExecutionIntegrationError,
        match="confirmation",
    ):
        integration.execute_verified_installation(
            preflight,
            None,
            None,
            (),
            confirmed=confirmation,
        )


@pytest.mark.parametrize(
    "value",
    [None, {}, (), "invalid"],
)
def test_invalid_preflight(value):
    with pytest.raises(
        integration.ExecutionIntegrationError,
        match="preflight",
    ):
        integration.execute_verified_installation(
            value,
            None,
            None,
            (),
            confirmed=True,
        )


@pytest.mark.parametrize(
    "timeout",
    [0, -1, 1801, True, None],
)
def test_invalid_timeout(preflight, timeout):
    with pytest.raises(
        integration.ExecutionIntegrationError,
        match="timeout",
    ):
        integration.execute_verified_installation(
            preflight,
            None,
            None,
            (),
            confirmed=True,
            timeout=timeout,
        )


def test_default_preflight_blocked(preflight):
    with pytest.raises(
        integration.ExecutionIntegrationError,
        match=r"^Live execution preparation unavailable\.$",
    ):
        integration.execute_verified_installation(
            preflight,
            None,
            None,
            (),
            confirmed=True,
        )


def test_fabricated_authorization_blocked(preflight):
    fabricated = replace(
        preflight,
        **{
            field: True
            for field in EXECUTION_REQUIREMENTS
        },
    )

    with pytest.raises(
        integration.ExecutionIntegrationError,
        match=r"^Live execution preparation unavailable\.$",
    ):
        integration.execute_verified_installation(
            fabricated,
            None,
            None,
            (),
            confirmed=True,
        )


def test_network_authorization_blocked(preflight):
    fabricated = replace(
        preflight,
        network_authorized=True,
    )

    with pytest.raises(
        integration.ExecutionIntegrationError,
        match=r"^Live execution preparation unavailable\.$",
    ):
        integration.execute_verified_installation(
            fabricated,
            None,
            None,
            (),
            confirmed=True,
        )


def test_repeated_execution_blocked(preflight):
    fabricated = replace(
        preflight,
        execution_performed=True,
    )

    with pytest.raises(
        integration.ExecutionIntegrationError,
        match=r"^Live execution preparation unavailable\.$",
    ):
        integration.execute_verified_installation(
            fabricated,
            None,
            None,
            (),
            confirmed=True,
        )


@pytest.fixture
def simulated_execution(
    preflight, tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from installer.installation_postcheck import (
        InstallationPostcheck,
    )

    from installer.installed_packages import (
        compare_installed_packages,
    )

    from installer.installed_file_integrity import (
        InstalledFileVerification,
    )

    root = tmp_path / "speedy_oscam_build"
    root.mkdir()

    binary = root / ".venv" / "bin"
    binary.mkdir(mode=0o700, parents=True)
    binary.parent.chmod(0o700)

    activation = binary / "activate"
    activation.write_text(
        "# Isolated test activation fixture\n",
        encoding="utf-8",
    )
    activation.chmod(0o600)

    assert binary.resolve() == binary
    assert binary.is_dir()
    assert activation.is_file()

    interpreter = str(
        root / ".venv/bin/python"
    )

    environment = {
        "PATH": "/usr/bin:/bin",
        "PYTHONNOUSERSITE": "1",
        "PIP_CONFIG_FILE": "/dev/null",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
        "PIP_NO_INDEX": "1",
        "PIP_NO_CACHE_DIR": "1",
    }

    bootstrap_command = (
        interpreter,
        "-I",
        "-c",
        "fixture-bootstrap",
        "--no-index",
        "--no-deps",
    )

    installation_command = (
        interpreter,
        "-I",
        "-m",
        "pip",
        "install",
        "--no-index",
        "--no-deps",
        "--require-hashes",
    )

    verification_command = (
        interpreter,
        "-I",
        "-m",
        "pip",
        "check",
    )

    bootstrap = SimpleNamespace(
        command=bootstrap_command,
        bootstrap=SimpleNamespace(
            execution_environment=tuple(
                environment.items()
            ),
        ),
    )

    dependency = SimpleNamespace(
        plan=SimpleNamespace(
            interpreter=Path(interpreter),
            installation_command=installation_command,
            verification_command=verification_command,
            execution_environment=tuple(
                environment.items()
            ),
        ),
    )

    import hashlib

    fixture_lock_digest = hashlib.sha256(
        b"isolated-execution-fixture-lock"
    ).hexdigest()

    preflight = replace(
        preflight,
        program_root=root,
        bootstrap=bootstrap,
        dependency_lock_sha256=fixture_lock_digest,
    )

    packages = compare_installed_packages(
        (("pip", "1.0"),),
        (("pip", "1.0"),),
    )

    postcheck = InstallationPostcheck(
        program_root=root,
        environment_root=root / ".venv",
        dependency_lock_sha256=(
            preflight.dependency_lock_sha256
        ),
        packages=packages,
        files=InstalledFileVerification(
            verified_files=1,
            verified_bytes=10,
        ),
    )

    state = SimpleNamespace(
        preflight=preflight,
        bootstrap=bootstrap,
        dependency=dependency,
        wheels=(),
        postcheck=postcheck,
        commands=(
            bootstrap_command,
            installation_command,
            verification_command,
        ),
        events=[],
        calls=[],
        fail_at=None,
        raise_at=None,
        invalid_returncode=None,
        postcheck_failure=False,
    )

    def authorize(value):
        assert value == state.preflight
        state.events.append("authorization")

    def revalidate(bootstrap_session, dependency_session):
        assert bootstrap_session is state.bootstrap
        assert dependency_session is state.dependency

        state.events.append("preflight")
        return state.preflight

    def runner(command, *, cwd, env, timeout):
        index = len(state.calls)

        state.calls.append(command)
        state.events.append("process")

        assert cwd == root
        assert env == environment
        assert timeout == 300

        if state.raise_at == index:
            raise RuntimeError("Simulated process exception")

        if state.fail_at == index:
            return SimpleNamespace(returncode=1)

        if state.invalid_returncode == index:
            return SimpleNamespace(returncode=False)

        return SimpleNamespace(returncode=0)

    def verify(value, wheels):
        assert value == state.preflight
        assert wheels == state.wheels

        state.events.append("postcheck")

        if state.postcheck_failure:
            raise RuntimeError("Simulated postcheck failure")

        return state.postcheck

    monkeypatch.setattr(
        integration,
        "require_execution_authorization",
        authorize,
    )

    monkeypatch.setattr(
        integration,
        "verify_installation_preflight",
        revalidate,
    )

    monkeypatch.setattr(
        integration,
        "run_installer_process",
        runner,
    )

    monkeypatch.setattr(
        integration,
        "verify_installation_postcheck",
        verify,
    )

    return state


























@pytest.mark.parametrize(
    "damage,expected_message",
    [
        (
            "changed_preflight",
            "Installation preflight changed.",
        ),
        (
            "interpreter",
            "Unsafe installation command: dependency_check",
        ),
        (
            "offline_flag",
            "Offline installation flags missing.",
        ),
        (
            "hash_flag",
            "Dependency hash enforcement missing.",
        ),
        (
            "network_environment",
            "Unsafe installation command: offline_dependencies",
        ),
        (
            "empty_command",
            "Unsafe installation command: dependency_check",
        ),
    ],
)
def test_isolated_execution_command_validation(
    simulated_execution,
    monkeypatch,
    damage,
    expected_message,
):
    """Isolated command validation, not live authorization proof."""
    state = simulated_execution
    plan = state.dependency.plan
    from types import SimpleNamespace

    preparation = SimpleNamespace(
        preflight=state.preflight,
    )
    runtime_evidence = object()
    runtime_checks = []
    prerequisite_checks = []
    evidence_checks = []
    live_checks = []
    claims = []
    forbidden_calls = []

    def simulated_live_check(
        candidate,
        preflight,
        bootstrap,
        dependency,
    ):
        assert candidate is preparation
        assert preflight is state.preflight
        assert bootstrap is state.bootstrap
        assert dependency is state.dependency

        live_checks.append(candidate)
        return candidate

    def simulated_claim(candidate):
        assert candidate is preparation
        claims.append(candidate)

    def prohibited(*args, **kwargs):
        forbidden_calls.append("unexpected execution")
        pytest.fail("Execution must not be reached.")

    monkeypatch.setattr(
        integration,
        "_require_live_execution_preparation",
        simulated_live_check,
    )

    monkeypatch.setattr(
        integration,
        "_claim_live_execution_attempt",
        simulated_claim,
    )

    monkeypatch.setattr(
        integration,
        "run_installer_process",
        prohibited,
    )

    monkeypatch.setattr(
        integration,
        "verify_installation_postcheck",
        prohibited,
    )

    monkeypatch.setattr(
        integration,
        "_register_live_execution_result",
        prohibited,
    )

    from installer import transaction_integration

    monkeypatch.setattr(
        transaction_integration,
        "_advance_live_execution_state",
        prohibited,
    )


    def simulated_runtime_collection(
        candidate, *,
        expected_backend_sha256,
        timeout,
        confirmed,
        extended_diagnostics,
    ):
        assert candidate is preparation
        assert candidate.preflight is state.preflight
        assert expected_backend_sha256 == (
            "523da3e7399044be5163aee6f57a77a6"
            "bef7454376e28f0a0627920bae1b76b6"
        )
        assert timeout == 300
        assert confirmed is True
        assert extended_diagnostics is True
        runtime_checks.append(candidate)
        return runtime_evidence

    def simulated_prerequisites(
        candidate,
        preflight,
        *,
        expected_backend_sha256,
        confirmed,
    ):
        assert candidate is preparation
        assert preflight is state.preflight
        assert expected_backend_sha256 == (
            "523da3e7399044be5163aee6f57a77a6"
            "bef7454376e28f0a0627920bae1b76b6"
        )
        assert confirmed is True
        prerequisite_checks.append(candidate)

    def simulated_evidence_verification(
        candidate,
        preflight,
        bootstrap,
        dependency,
        evidence,
        *,
        expected_backend_sha256,
        confirmed,
    ):
        assert candidate is preparation
        assert preflight is state.preflight
        assert bootstrap is state.bootstrap
        assert dependency is state.dependency
        assert evidence is runtime_evidence
        assert expected_backend_sha256 == (
            "523da3e7399044be5163aee6f57a77a6"
            "bef7454376e28f0a0627920bae1b76b6"
        )
        assert confirmed is True
        evidence_checks.append(candidate)
        return True

    monkeypatch.setattr(
        integration,
        "_collect_local_runtime_evidence",
        simulated_runtime_collection,
    )

    monkeypatch.setattr(
        integration,
        "verify_local_execution_prerequisites",
        simulated_prerequisites,
    )

    monkeypatch.setattr(
        integration,
        "_verify_bound_local_runtime_evidence",
        simulated_evidence_verification,
    )

    from installer import supervised_execution_adapter

    monkeypatch.setattr(
        supervised_execution_adapter,
        "execute_supervised_phase",
        prohibited,
    )

    if damage == "changed_preflight":
        def changed_preflight(*args):
            state.events.append("preflight")
            return replace(
                state.preflight,
                dependency_lock_sha256="f" * 64,
            )

        monkeypatch.setattr(
            integration,
            "verify_installation_preflight",
            changed_preflight,
        )

    elif damage == "interpreter":
        plan.verification_command = (
            "/unexpected/python",
            "-m",
            "pip",
            "check",
        )

    elif damage == "offline_flag":
        assert "--no-index" in plan.installation_command

        plan.installation_command = tuple(
            arg for arg in plan.installation_command
            if arg != "--no-index"
        )

    elif damage == "hash_flag":
        assert "--require-hashes" in plan.installation_command

        plan.installation_command = tuple(
            arg for arg in plan.installation_command
            if arg != "--require-hashes"
        )

    elif damage == "network_environment":
        environment = dict(plan.execution_environment)
        assert environment["PIP_NO_INDEX"] == "1"
        environment["PIP_NO_INDEX"] = "0"
        plan.execution_environment = tuple(
            environment.items()
        )

    elif damage == "empty_command":
        plan.verification_command = ()

    else:
        pytest.fail("Unknown damage.")

    with pytest.raises(
        integration.ExecutionIntegrationError
    ) as captured:
        integration.execute_verified_installation(
            state.preflight,
            state.bootstrap,
            state.dependency,
            state.wheels,
            confirmed=True,
            live_preparation=preparation,
            local_backend_sha256="523da3e7399044be5163aee6f57a77a6bef7454376e28f0a0627920bae1b76b6",
        )

    assert str(captured.value) == expected_message

    assert claims == [preparation]
    assert runtime_checks == [preparation]
    assert not forbidden_calls
    assert not state.calls
    assert "postcheck" not in state.events

    if damage == "changed_preflight":
        assert len(live_checks) == 4
        assert prerequisite_checks == [preparation]
        assert evidence_checks == [preparation]
        assert state.events == [
            "preflight",
        ]
    else:
        assert len(live_checks) == 7
        assert prerequisite_checks == [preparation] * 2
        assert evidence_checks == [preparation] * 2
        assert state.events == [
            "preflight",
        ]

    assert id(preparation) not in (
        integration._LIVE_EXECUTION_RESULTS
    )

    assert id(preparation) not in (
        integration._LIVE_EXECUTION_ATTEMPTS
    )

    print("PASSED: Exact rejection:", expected_message)
    print("PASSED: No installation process.")
    print("PASSED: No persistent execution transition.")
    print("PASSED: No installation postcheck.")
    print("PASSED: No result registration.")



@pytest.mark.parametrize(
    "damage",
    (
        "zero_postcheck",
        "different_postcheck",
        "uppercase_postcheck",
        "empty_postcheck",
        "missing_postcheck",
        "matching_zero_digests",
    ),
)
def test_isolated_original_result_digest_validation(
    simulated_execution,
    damage,
):
    state = simulated_execution
    candidate = state.preflight
    postcheck = state.postcheck

    original_digest = candidate.dependency_lock_sha256

    assert len(original_digest) == 64
    assert original_digest != "0" * 64
    assert postcheck.dependency_lock_sha256 == original_digest

    baseline = integration.ExecutionIntegrationResult(
        program_root=candidate.program_root,
        completed_phases=(
            "offline_bootstrap",
            "offline_dependencies",
            "dependency_check",
            "installation_postcheck",
        ),
        postcheck=postcheck,
    )

    assert (
        integration._validate_execution_postcheck_binding(
            baseline,
            candidate,
            candidate.program_root,
        )
        is baseline
    )

    values = {
        "zero_postcheck": "0" * 64,
        "different_postcheck": "b" * 64,
        "uppercase_postcheck": "A" * 64,
        "empty_postcheck": "",
        "missing_postcheck": None,
        "matching_zero_digests": "0" * 64,
    }

    digest = values[damage]

    assert digest != original_digest

    damaged_postcheck = replace(
        postcheck,
        dependency_lock_sha256=digest,
    )

    if damage == "matching_zero_digests":
        candidate = replace(
            candidate,
            dependency_lock_sha256=digest,
        )

        assert (
            candidate.dependency_lock_sha256
            == damaged_postcheck.dependency_lock_sha256
        )

    result = replace(
        baseline,
        postcheck=damaged_postcheck,
    )

    with pytest.raises(
        integration.ExecutionIntegrationError
    ) as captured:

        integration._validate_execution_postcheck_binding(
            result,
            candidate,
            candidate.program_root,
        )

    assert str(captured.value) == (
        "Execution dependency lock mismatch."
    )

    assert state.preflight.dependency_lock_sha256 == original_digest
    assert state.postcheck.dependency_lock_sha256 == original_digest

    assert not state.calls
    assert not state.events
    assert not integration._LIVE_EXECUTION_RESULTS
    assert not integration._LIVE_EXECUTION_ATTEMPTS

    print("PASSED: Valid baseline accepted.")
    print("PASSED: Invalid digest rejected:", damage)
    print("PASSED: Original evidence preserved.")
    print("PASSED: No installation or authorization.")
