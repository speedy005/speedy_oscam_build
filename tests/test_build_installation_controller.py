"""Independent installation controller regression."""

from pathlib import Path

import pytest

from installer.installation_controller import (
    plan_installation,
)

from installer.foundation import (
    REQUIRED_PROGRAM_FILES,
    REQUIRED_ENVIRONMENT_FILES,
)


@pytest.fixture
def environment(tmp_path):
    parent = tmp_path / "Patch Manager"
    runtime = tmp_path / "runtime"
    home = tmp_path / "home"

    for path in (parent, runtime, home):
        path.mkdir(mode=0o700)

    (parent / "existing-manager.txt").write_text(
        "unchanged"
    )

    (runtime / "settings").write_text(
        "existing settings"
    )

    return parent, runtime, home


def plan(environment):
    parent, runtime, home = environment

    return plan_installation(
        parent,
        runtime_root=runtime,
        home=home,
    )


def populate(root):
    for relative in (
        REQUIRED_PROGRAM_FILES
        + REQUIRED_ENVIRONMENT_FILES
    ):
        path = root / relative
        path.parent.mkdir(
            parents=True, exist_ok=True
        )

        path.write_text(
            "1.0.0\n"
            if relative == "VERSION"
            else "fixture\n"
        )

    (root / ".venv/bin/python").chmod(0o700)


def test_first_installation(environment):
    parent, runtime, home = environment

    decision = plan(environment)

    assert decision.status == "not_installed"
    assert decision.action == "install"

    assert decision.layout.program_root == (
        parent / "speedy_oscam_build"
    )

    assert decision.layout.runtime_root == runtime
    assert decision.runtime_present
    assert decision.preserve_runtime

    assert not decision.installation_performed
    assert not decision.network_performed
    assert not decision.startup_performed

    assert not decision.layout.program_root.exists()
    assert not decision.control_root.exists()

    assert (
        runtime / "settings"
    ).read_text() == "existing settings"

    assert (
        parent / "existing-manager.txt"
    ).read_text() == "unchanged"


def test_existing_installation(environment):
    root = (
        environment[0] / "speedy_oscam_build"
    )

    populate(root)

    decision = plan(environment)

    assert decision.status == "verification_required"
    assert decision.action == "verify"
    assert decision.version == "1.0.0"
    assert not decision.missing
    assert not decision.invalid


def test_incomplete_installation(environment):
    root = (
        environment[0] / "speedy_oscam_build"
    )

    populate(root)

    (root / "requirements.txt").unlink()

    decision = plan(environment)

    assert decision.action == "repair_required"
    assert "requirements.txt" in decision.missing


def test_unsafe_installation(environment):
    root = (
        environment[0] / "speedy_oscam_build"
    )

    populate(root)

    version = root / "VERSION"
    version.unlink()
    version.symlink_to(environment[1] / "settings")

    decision = plan(environment)

    assert decision.action == "blocked"
    assert "VERSION" in decision.invalid


def test_symlink_installation_target(environment):
    target = (
        environment[0] / "speedy_oscam_build"
    )

    target.symlink_to(
        environment[1],
        target_is_directory=True,
    )

    with pytest.raises(ValueError):
        plan(environment)


@pytest.mark.parametrize(
    "parent",
    [Path("/"), Path("relative"), None],
)
def test_invalid_parent(environment, parent):
    with pytest.raises(ValueError):
        plan_installation(
            parent,
            runtime_root=environment[1],
            home=environment[2],
        )


def test_runtime_overlap(environment):
    parent, _, home = environment

    with pytest.raises(ValueError):
        plan_installation(
            parent,
            runtime_root=parent / "runtime",
            home=home,
        )


def test_missing_runtime_not_created(environment):
    parent, runtime, home = environment

    missing = runtime / "not-created"

    decision = plan_installation(
        parent,
        runtime_root=missing,
        home=home,
    )

    assert decision.action == "install"
    assert not decision.runtime_present
    assert not missing.exists()


def test_repeated_planning_is_read_only(environment):
    first = plan(environment)
    second = plan(environment)

    assert first == second

    assert not first.layout.program_root.exists()
    assert not first.control_root.exists()
