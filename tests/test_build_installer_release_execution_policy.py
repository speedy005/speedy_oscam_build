"""Regression tests for release execution prerequisites."""

import pytest

from installer import release_execution_policy as policy

from installer.installation_preflight import (
    InstallationPreflight,
)

from installer.offline_execution import (
    require_execution_authorization,
    OfflineExecutionError,
)

from installer.process_isolation import (
    require_production_isolation,
    ProcessIsolationError,
)

from installer.process_supervisor_execution import (
    require_supervised_installer_execution,
)


VERIFICATIONS = (
    "shared_environment_verified",
    "dependency_snapshot_verified",
    "combined_destinations_verified",
    "combined_entry_points_verified",
    "release_authentication_verified",
    "runtime_scheme_verified",
    "filesystem_isolation_verified",
    "network_isolation_verified",
    "generated_script_contents_verified",
)

DISABLED_FLAGS = (
    "bootstrap_authorized",
    "installation_authorized",
    "network_authorized",
    "execution_performed",
)


@pytest.fixture
def preflight():
    candidate = object.__new__(InstallationPreflight)

    for name in VERIFICATIONS:
        object.__setattr__(candidate, name, True)

    for name in DISABLED_FLAGS:
        object.__setattr__(candidate, name, False)

    return candidate


def test_complete_policy_fields():
    assert policy.REQUIRED_VERIFICATIONS == VERIFICATIONS
    assert policy.REQUIRED_DISABLED_FLAGS == DISABLED_FLAGS


def test_complete_static_prerequisites(preflight):
    assert (
        policy.verify_release_execution_prerequisites(
            preflight
        ) is None
    )


@pytest.mark.parametrize("name", VERIFICATIONS)
@pytest.mark.parametrize(
    "invalid",
    [False, None, 0, 1, "true", (), object()],
)
def test_missing_verification(preflight, name, invalid):
    object.__setattr__(preflight, name, invalid)

    with pytest.raises(
        policy.ReleaseExecutionPolicyError,
        match=name,
    ):
        policy.verify_release_execution_prerequisites(
            preflight
        )


@pytest.mark.parametrize("name", DISABLED_FLAGS)
@pytest.mark.parametrize(
    "invalid",
    [True, None, 0, 1, "false", (), object()],
)
def test_unexpected_authorization(preflight, name, invalid):
    object.__setattr__(preflight, name, invalid)

    with pytest.raises(
        policy.ReleaseExecutionPolicyError,
        match=name,
    ):
        policy.verify_release_execution_prerequisites(
            preflight
        )


@pytest.mark.parametrize(
    "invalid",
    [None, {}, (), True, 1, "preflight", object()],
)
def test_foreign_preflight(invalid):
    with pytest.raises(
        policy.ReleaseExecutionPolicyError,
        match="Exact installation preflight required",
    ):
        policy.verify_release_execution_prerequisites(
            invalid
        )


def test_repeated_verification_preserves_flags(preflight):
    names = VERIFICATIONS + DISABLED_FLAGS

    before = tuple(
        getattr(preflight, name)
        for name in names
    )

    for _ in range(20):
        assert (
            policy.verify_release_execution_prerequisites(
                preflight
            ) is None
        )

    after = tuple(
        getattr(preflight, name)
        for name in names
    )

    assert before == after


def test_static_evidence_is_not_authorization(preflight):
    policy.verify_release_execution_prerequisites(
        preflight
    )

    with pytest.raises(
        OfflineExecutionError,
        match="Execution blocked:",
    ):
        require_execution_authorization(preflight)


def test_modified_flags_cannot_authorize(preflight):
    object.__setattr__(
        preflight,
        "bootstrap_authorized",
        True,
    )

    object.__setattr__(
        preflight,
        "installation_authorized",
        True,
    )

    with pytest.raises(
        OfflineExecutionError,
        match="Production execution capability unavailable",
    ):
        require_execution_authorization(preflight)


def test_production_isolation_remains_disabled():
    with pytest.raises(
        ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        require_production_isolation()


def test_supervisor_remains_disabled():
    with pytest.raises(
        ProcessIsolationError,
        match="Production isolation capability unavailable",
    ):
        require_supervised_installer_execution()
