"""Diagnostic installer stage policy regression tests."""

from dataclasses import fields

import pytest

from installer.installation_preflight import (
    InstallationPreflight,
)

from installer.release_execution_policy import (
    REQUIRED_VERIFICATIONS,
    REQUIRED_DISABLED_FLAGS,
    ReleaseExecutionPolicyError,
    verify_release_stage_prerequisites,
    verify_release_execution_prerequisites,
)

from installer.release_verification_stages import (
    VerificationStage,
)


COMMON = (
    "shared_environment_verified",
    "dependency_snapshot_verified",
    "combined_destinations_verified",
    "combined_entry_points_verified",
    "release_authentication_verified",
    "runtime_scheme_verified",
)

ISOLATION = (
    "filesystem_isolation_verified",
    "network_isolation_verified",
)

POST = (
    "generated_script_contents_verified",
)

STAGES = (
    VerificationStage.PREPARATION,
    VerificationStage.PROCESS_ISOLATION,
    VerificationStage.POST_EXECUTION,
)

REQUIRED = {
    STAGES[0]: COMMON,
    STAGES[1]: COMMON + ISOLATION,
    STAGES[2]: COMMON + ISOLATION + POST,
}


def make_preflight(stage):
    values = {
        field.name: None
        for field in fields(InstallationPreflight)
    }

    for name in REQUIRED_VERIFICATIONS:
        values[name] = name in REQUIRED[stage]

    for name in REQUIRED_DISABLED_FLAGS:
        values[name] = False

    return InstallationPreflight(**values)


@pytest.mark.parametrize("stage", STAGES)
def test_complete_stage(stage):
    preflight = make_preflight(stage)

    assert verify_release_stage_prerequisites(
        preflight,
        stage=stage,
    ) is None


@pytest.mark.parametrize(
    "stage,name",
    [
        (stage, name)
        for stage in STAGES
        for name in REQUIRED[stage]
    ],
)
@pytest.mark.parametrize(
    "invalid",
    [False, None, 0, 1, "true"],
)
def test_missing_stage_evidence(stage, name, invalid):
    preflight = make_preflight(stage)

    object.__setattr__(
        preflight,
        name,
        invalid,
    )

    with pytest.raises(
        ReleaseExecutionPolicyError,
        match="Release stage prerequisites missing:",
    ) as caught:
        verify_release_stage_prerequisites(
            preflight,
            stage=stage,
        )

    assert name in str(caught.value)


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize(
    "name",
    REQUIRED_DISABLED_FLAGS,
)
@pytest.mark.parametrize(
    "invalid",
    [True, None, 0, 1],
)
def test_static_authorization_rejected(
    stage,
    name,
    invalid,
):
    preflight = make_preflight(stage)

    object.__setattr__(
        preflight,
        name,
        invalid,
    )

    with pytest.raises(
        ReleaseExecutionPolicyError,
        match="Unexpected static authorization:",
    ):
        verify_release_stage_prerequisites(
            preflight,
            stage=stage,
        )


@pytest.mark.parametrize(
    "invalid",
    [None, True, False, 0, 1, "", "preparation"],
)
def test_invalid_stage(invalid):
    with pytest.raises(
        ReleaseExecutionPolicyError,
        match="Exact verification stage required",
    ):
        verify_release_stage_prerequisites(
            make_preflight(STAGES[0]),
            stage=invalid,
        )


@pytest.mark.parametrize(
    "invalid",
    [None, {}, object(), True],
)
def test_foreign_preflight(invalid):
    with pytest.raises(
        ReleaseExecutionPolicyError,
        match="Exact installation preflight required",
    ):
        verify_release_stage_prerequisites(
            invalid,
            stage=STAGES[0],
        )


def test_generated_scripts_not_required_early():
    for stage in STAGES[:2]:
        preflight = make_preflight(stage)

        assert (
            preflight.generated_script_contents_verified
            is False
        )

        assert verify_release_stage_prerequisites(
            preflight,
            stage=stage,
        ) is None


def test_legacy_policy_preserved():
    with pytest.raises(
        ReleaseExecutionPolicyError,
        match="Release prerequisites missing:",
    ):
        verify_release_execution_prerequisites(
            make_preflight(STAGES[0])
        )

    assert verify_release_execution_prerequisites(
        make_preflight(STAGES[2])
    ) is None


@pytest.mark.parametrize("stage", STAGES)
def test_no_mutation_or_authorization(stage):
    preflight = make_preflight(stage)

    before = vars(preflight).copy()

    for _ in range(5):
        assert verify_release_stage_prerequisites(
            preflight,
            stage=stage,
        ) is None

    assert vars(preflight) == before

    for name in REQUIRED_DISABLED_FLAGS:
        assert getattr(preflight, name) is False


def test_complete_requirement_coverage():
    assert set(REQUIRED[STAGES[2]]) == set(
        REQUIRED_VERIFICATIONS
    )
