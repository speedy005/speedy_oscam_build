"""Combined installation orchestration tests."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

import installer.installation_integration as integration
import installer.release_deployment as deployment

from installer.release_verification import VerifiedRelease


@pytest.fixture
def sandbox():
    with TemporaryDirectory(
        prefix="speedy-install-integration-"
    ) as temporary:

        root = Path(temporary).resolve()

        for name in (
            "release",
            "runtime",
            "installation-control",
        ):
            (root / name).mkdir(mode=0o700)

        (root / "runtime/settings").write_text(
            "unchanged"
        )

        yield root


@pytest.fixture
def release(sandbox, monkeypatch):
    root = sandbox / "release"

    files = {
        "VERSION": b"1.0.0\n",
        "requirements.txt": b"fixture\n",
        "start.sh": b"#!/bin/sh\n",
        "app/__init__.py": b"",
    }

    for name, content in files.items():
        path = root / name

        path.parent.mkdir(
            parents=True, exist_ok=True
        )

        path.write_bytes(content)

    manifest = SimpleNamespace(
        version="1.0.0",
        files=tuple(
            SimpleNamespace(path=name)
            for name in files
        ),
    )

    def verify(path, expected):
        actual = {
            str(file.relative_to(path)): file.read_bytes()
            for file in path.rglob("*")
            if file.is_file()
        }

        if actual != files:
            raise ValueError("Fixture manifest mismatch.")

        return manifest

    monkeypatch.setattr(
        deployment, "verify_manifest", verify
    )

    return VerifiedRelease(
        root=root,
        manifest=manifest,
        archive=None,
        expectation=SimpleNamespace(
            version="1.0.0"
        ),
    )


def fake_runner(sandbox, fail_at=None):
    calls = []

    def run(command, *, cwd, env):
        calls.append(command)

        if len(calls) == fail_at:
            return SimpleNamespace(returncode=1)

        if len(calls) == 1:
            environment = (
                sandbox / "speedy_oscam_build/.venv"
            )

            (environment / "bin").mkdir(
                parents=True
            )

            (environment / "pyvenv.cfg").write_text(
                "fixture"
            )

            python = environment / "bin/python"
            python.write_text("fixture")
            python.chmod(0o700)

        return SimpleNamespace(returncode=0)

    return run, calls


def state(sandbox):
    return integration.read_installation_state(
        sandbox / "installation-control"
    )


def install(release, sandbox, runner):
    return integration.run_isolated_installation(
        release,
        sandbox,
        runner=runner,
        confirmed=True,
    )


def test_complete_installation(release, sandbox):
    runner, calls = fake_runner(sandbox)

    result = install(release, sandbox, runner)

    assert len(calls) == 2
    assert result.status == "simulation_complete"
    assert len(result.completed_phases) == 2
    assert not result.dependencies_verified
    assert result.offline_installation_required
    assert not result.installation_complete
    assert not result.startup_authorized
    assert not result.production_authorized

    assert state(sandbox)["state"] == (
        "simulation_complete"
    )

    assert state(sandbox)["startup_authorized"] is False

    assert (
        sandbox / "runtime/settings"
    ).read_text() == "unchanged"


@pytest.mark.parametrize("phase", [1, 2])
def test_failed_installation(release, sandbox, phase):
    runner, calls = fake_runner(
        sandbox, fail_at=phase
    )

    with pytest.raises(RuntimeError):
        install(release, sandbox, runner)

    assert len(calls) == phase
    assert state(sandbox)["state"] == "failed"
    assert state(sandbox)["startup_authorized"] is False

    assert (
        sandbox / "runtime/settings"
    ).read_text() == "unchanged"


def test_deployment_failure(release, sandbox):
    (release.root / "VERSION").write_text("damaged")

    runner, calls = fake_runner(sandbox)

    with pytest.raises(ValueError):
        install(release, sandbox, runner)

    assert not calls
    assert state(sandbox)["state"] == "failed"


def test_repeated_installation_refused(release, sandbox):
    runner, calls = fake_runner(sandbox)

    install(release, sandbox, runner)

    before = state(sandbox)

    with pytest.raises(ValueError):
        install(release, sandbox, runner)

    assert state(sandbox) == before
    assert len(calls) == 2


def test_existing_target_preserved(release, sandbox):
    target = sandbox / "speedy_oscam_build"
    target.mkdir()

    marker = target / "existing"
    marker.write_text("unchanged")

    runner, calls = fake_runner(sandbox)

    with pytest.raises(ValueError):
        install(release, sandbox, runner)

    assert not calls
    assert marker.read_text() == "unchanged"
    assert state(sandbox) is None


def test_confirmation_required(release, sandbox):
    runner, calls = fake_runner(sandbox)

    with pytest.raises(ValueError):
        integration.run_isolated_installation(
            release,
            sandbox,
            runner=runner,
        )

    assert not calls
    assert state(sandbox) is None


def test_damaged_state_blocks_installation(
    release, sandbox
):
    path = (
        sandbox / "installation-control"
        / integration.STATE_NAME
    )

    path.write_text("invalid")
    path.chmod(0o600)

    runner, calls = fake_runner(sandbox)

    with pytest.raises(ValueError):
        install(release, sandbox, runner)

    assert not calls
    assert path.read_text() == "invalid"


def test_persistent_interruption_state(
    release, sandbox
):
    integration._persist_state(
        sandbox / "installation-control",
        "1.0.0",
        "files_deployed",
    )

    runner, calls = fake_runner(sandbox)

    with pytest.raises(ValueError):
        install(release, sandbox, runner)

    assert not calls
    assert state(sandbox)["state"] == "files_deployed"


@pytest.mark.parametrize(
    "field,value",
    [
        ("dependencies_verified", True),
        ("offline_installation_required", False),
        ("installation_complete", True),
        ("production_authorized", True),
        ("simulated", False),
    ],
)
def test_unexpected_environment_authorization(
    release, sandbox, monkeypatch, field, value
):
    from dataclasses import replace
    from installer.environment_execution import (
        EnvironmentExecutionResult,
    )

    result = EnvironmentExecutionResult(
        program_root=sandbox / "speedy_oscam_build",
        completed_phases=(
            "environment_creation",
            "python_verification",
        ),
        environment_verified=True,
    )

    result = replace(result, **{field: value})

    monkeypatch.setattr(
        integration,
        "execute_isolated_environment",
        lambda *args, **kwargs: result,
    )

    runner, calls = fake_runner(sandbox)

    with pytest.raises(ValueError):
        install(release, sandbox, runner)

    assert not calls
    assert state(sandbox)["state"] == "failed"
    assert state(sandbox)["startup_authorized"] is False
