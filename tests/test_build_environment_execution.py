"""Environment execution orchestration regression."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from installer.environment_execution import (
    execute_isolated_environment,
    EnvironmentExecutionError,
)


@pytest.fixture
def sandbox():
    with TemporaryDirectory(
        prefix="speedy-install-integration-"
    ) as temporary:
        root = Path(temporary).resolve()

        program = root / "speedy_oscam_build"
        runtime = root / "runtime"

        program.mkdir(mode=0o700)
        runtime.mkdir(mode=0o700)

        (program / "requirements.txt").write_text(
            "fixture-dependency\n"
        )

        (runtime / "settings").write_text(
            "unchanged"
        )

        yield root


def fake_runner(sandbox, *, fail_at=None):
    calls = []

    def run(command, *, cwd, env):
        calls.append((command, cwd, env))

        if len(calls) == fail_at:
            return SimpleNamespace(returncode=1)

        if len(calls) == 1:
            environment = (
                sandbox / "speedy_oscam_build" / ".venv"
            )

            (environment / "bin").mkdir(
                parents=True
            )

            (environment / "pyvenv.cfg").write_text(
                "fixture environment"
            )

            python = environment / "bin/python"
            python.write_text("fixture interpreter")
            python.chmod(0o700)

        return SimpleNamespace(returncode=0)

    return run, calls


def test_complete_execution(sandbox):
    runner, calls = fake_runner(sandbox)

    result = execute_isolated_environment(
        sandbox,
        runner=runner,
        confirmed=True,
    )

    assert len(calls) == 2

    assert result.completed_phases == (
        "environment_creation",
        "python_verification",
    )

    assert result.environment_verified
    assert not result.dependencies_verified
    assert result.offline_installation_required
    assert result.simulated
    assert not result.production_authorized
    assert not result.installation_complete

    assert (
        sandbox / "runtime/settings"
    ).read_text() == "unchanged"


@pytest.mark.parametrize("phase", [1, 2])
def test_failed_phase_stops_execution(sandbox, phase):
    runner, calls = fake_runner(
        sandbox, fail_at=phase
    )

    with pytest.raises(EnvironmentExecutionError):
        execute_isolated_environment(
            sandbox,
            runner=runner,
            confirmed=True,
        )

    assert len(calls) == phase

    assert (
        sandbox / "runtime/settings"
    ).read_text() == "unchanged"


def test_runner_exception(sandbox):
    def runner(*args, **kwargs):
        raise OSError("Simulated execution error")

    with pytest.raises(EnvironmentExecutionError):
        execute_isolated_environment(
            sandbox,
            runner=runner,
            confirmed=True,
        )


def test_missing_environment_refused(sandbox):
    def runner(*args, **kwargs):
        return SimpleNamespace(returncode=0)

    with pytest.raises(EnvironmentExecutionError):
        execute_isolated_environment(
            sandbox,
            runner=runner,
            confirmed=True,
        )


def test_confirmation_required(sandbox):
    runner, calls = fake_runner(sandbox)

    with pytest.raises(ValueError):
        execute_isolated_environment(
            sandbox,
            runner=runner,
        )

    assert not calls


def test_invalid_runner(sandbox):
    with pytest.raises(ValueError):
        execute_isolated_environment(
            sandbox,
            runner=None,
            confirmed=True,
        )


def test_invalid_sandbox(tmp_path):
    with pytest.raises(ValueError):
        execute_isolated_environment(
            tmp_path,
            runner=lambda *a, **kw: None,
            confirmed=True,
        )


def test_progress_reporting(sandbox):
    runner, calls = fake_runner(sandbox)
    events = []

    execute_isolated_environment(
        sandbox,
        runner=runner,
        confirmed=True,
        progress=lambda *args: events.append(args),
    )

    assert len(events) == 4
    assert events[0] == (
        "environment_creation", 0, 2
    )
    assert events[-1] == (
        "python_verification", 2, 2
    )


def test_clean_execution_environment(
    sandbox, monkeypatch
):
    monkeypatch.setenv(
        "PYTHONPATH", "/other/application"
    )

    monkeypatch.setenv(
        "VIRTUAL_ENV", "/other/venv"
    )

    monkeypatch.setenv(
        "PIP_TARGET", "/other/target"
    )

    runner, calls = fake_runner(sandbox)

    execute_isolated_environment(
        sandbox,
        runner=runner,
        confirmed=True,
    )

    for command, cwd, environment in calls:
        assert "PYTHONPATH" not in environment
        assert "VIRTUAL_ENV" not in environment
        assert "PIP_TARGET" not in environment
        assert environment["PYTHONNOUSERSITE"] == "1"
        assert environment["PIP_NO_INDEX"] == "1"
        assert environment["PIP_NO_CACHE_DIR"] == "1"
        assert "pip" not in command

        assert cwd == (
            sandbox / "speedy_oscam_build"
        )


def test_existing_environment_preserved(sandbox):
    environment = (
        sandbox / "speedy_oscam_build/.venv"
    )

    environment.mkdir()

    marker = environment / "existing"
    marker.write_text("unchanged")

    runner, calls = fake_runner(sandbox)

    with pytest.raises(ValueError):
        execute_isolated_environment(
            sandbox,
            runner=runner,
            confirmed=True,
        )

    assert not calls
    assert marker.read_text() == "unchanged"
