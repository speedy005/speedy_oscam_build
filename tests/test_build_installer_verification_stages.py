"""Verification stage mapping regression tests."""

import pytest

from installer.release_verification_stages import (
    VerificationStage,
    VerificationStageError,
    verification_stage,
    requirements_for_stage,
    all_verification_requirements,
)


@pytest.mark.parametrize(
    "name,stage",
    [
        (
            "release_authentication_verified",
            VerificationStage.PREPARATION,
        ),
        (
            "runtime_scheme_verified",
            VerificationStage.PREPARATION,
        ),
        (
            "filesystem_isolation_verified",
            VerificationStage.PROCESS_ISOLATION,
        ),
        (
            "network_isolation_verified",
            VerificationStage.PROCESS_ISOLATION,
        ),
        (
            "generated_script_contents_verified",
            VerificationStage.POST_EXECUTION,
        ),
    ],
)
def test_exact_stage_mapping(name, stage):
    assert verification_stage(name) is stage


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        True,
        False,
        0,
        1,
        "",
        "unknown",
        "production_authorized",
        "installation_authorized",
        "startup_authorized",
        "network_authorized",
        "execution_performed",
        [],
        {},
        b"runtime_scheme_verified",
    ],
)
def test_invalid_requirement(invalid):
    with pytest.raises(VerificationStageError):
        verification_stage(invalid)


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        True,
        False,
        0,
        "",
        "preparation",
        "process_isolation",
        "post_execution",
        [],
        {},
    ],
)
def test_invalid_stage(invalid):
    with pytest.raises(VerificationStageError):
        requirements_for_stage(invalid)


def test_preparation_requirements():
    assert requirements_for_stage(
        VerificationStage.PREPARATION
    ) == (
        "release_authentication_verified",
        "runtime_scheme_verified",
    )


def test_isolation_requirements():
    assert requirements_for_stage(
        VerificationStage.PROCESS_ISOLATION
    ) == (
        "filesystem_isolation_verified",
        "network_isolation_verified",
    )


def test_post_execution_requirements():
    assert requirements_for_stage(
        VerificationStage.POST_EXECUTION
    ) == (
        "generated_script_contents_verified",
    )


def test_complete_unique_requirements():
    names = all_verification_requirements()

    assert type(names) is tuple
    assert len(names) == 5
    assert len(set(names)) == 5

    combined = tuple(
        name
        for stage in VerificationStage
        for name in requirements_for_stage(stage)
    )

    assert combined == names


def test_no_authorization_requirements():
    for name in all_verification_requirements():
        assert "authorized" not in name
        assert "execution_performed" != name


def test_generated_scripts_not_required_before_execution():
    name = "generated_script_contents_verified"

    assert name not in requirements_for_stage(
        VerificationStage.PREPARATION
    )

    assert name not in requirements_for_stage(
        VerificationStage.PROCESS_ISOLATION
    )

    assert name in requirements_for_stage(
        VerificationStage.POST_EXECUTION
    )


def test_requirement_mapping_is_immutable():
    from installer.release_verification_stages import (
        _REQUIREMENTS,
    )

    with pytest.raises(TypeError):
        _REQUIREMENTS["production_authorized"] = (
            VerificationStage.PREPARATION
        )


def test_string_subclass_rejected():
    class DerivedString(str):
        pass

    with pytest.raises(VerificationStageError):
        verification_stage(
            DerivedString("runtime_scheme_verified")
        )
