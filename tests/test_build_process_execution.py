"""Controlled installer process regression."""

from types import SimpleNamespace
import subprocess
import signal

import pytest

import installer.process_execution as execution


@pytest.fixture
def environment():
    return {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "PIP_CONFIG_FILE": "/dev/null",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
        "PIP_NO_INDEX": "1",
        "PIP_NO_CACHE_DIR": "1",
    }


@pytest.fixture(autouse=True)
def prevent_real_execution(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("Unexpected real process execution.")

    monkeypatch.setattr(
        execution.subprocess, "Popen", blocked
    )

    monkeypatch.setattr(
        execution.os, "killpg", blocked
    )


def test_success(tmp_path, environment, monkeypatch):
    calls = []

    def start(command, **kwargs):
        calls.append((command, kwargs))

        return SimpleNamespace(
            pid=12345,
            wait=lambda **kwargs: 0,
        )

    monkeypatch.setattr(
        execution.subprocess, "Popen", start
    )

    result = execution.run_installer_process(
        ("/usr/bin/python3", "-I", "--version"),
        cwd=tmp_path,
        env=environment,
    )

    assert result.returncode == 0
    assert len(calls) == 1

    options = calls[0][1]

    assert options["shell"] is False
    assert options["close_fds"] is True
    assert options["start_new_session"] is True
    assert options["stdin"] == subprocess.DEVNULL
    assert options["env"] == environment
    assert options["env"] is not environment


@pytest.mark.parametrize("code", [1, 2, -9, True])
def test_failed_process(
    tmp_path, environment, monkeypatch, code
):
    monkeypatch.setattr(
        execution.subprocess,
        "Popen",
        lambda *args, **kwargs: SimpleNamespace(
            pid=12345,
            wait=lambda **kwargs: code,
        ),
    )

    with pytest.raises(execution.ProcessExecutionError):
        execution.run_installer_process(
            ("/usr/bin/python3",),
            cwd=tmp_path,
            env=environment,
        )


def test_timeout(tmp_path, environment, monkeypatch):
    waits = []
    signals = []

    def wait(*, timeout):
        waits.append(timeout)

        if len(waits) == 1:
            raise subprocess.TimeoutExpired(
                "fixture", timeout
            )

        return -9

    monkeypatch.setattr(
        execution.subprocess,
        "Popen",
        lambda *args, **kwargs: SimpleNamespace(
            pid=12345,
            wait=wait,
        ),
    )

    monkeypatch.setattr(
        execution.os,
        "killpg",
        lambda *args: signals.append(args),
    )

    with pytest.raises(
        execution.ProcessExecutionError,
        match="timed out",
    ):
        execution.run_installer_process(
            ("/usr/bin/python3",),
            cwd=tmp_path,
            env=environment,
            timeout=5,
        )

    assert waits == [5, 10]
    assert signals == [(12345, signal.SIGKILL)]


@pytest.mark.parametrize(
    "name,value",
    [
        ("PYTHONPATH", "/unsafe"),
        ("LD_PRELOAD", "/unsafe"),
        ("PIP_INDEX_URL", "https://example.invalid"),
        ("PIP_NO_INDEX", "0"),
        ("PIP_CONFIG_FILE", "/unsafe"),
        ("PATH", "/unsafe"),
        ("HOME", "/unsafe"),
    ],
)
def test_unsafe_environment(
    tmp_path, environment, name, value
):
    environment[name] = value

    with pytest.raises(ValueError):
        execution.run_installer_process(
            ("/usr/bin/python3",),
            cwd=tmp_path,
            env=environment,
        )


@pytest.mark.parametrize(
    "command",
    [
        (),
        ("python3",),
        ("/usr/bin/python3", "\x00"),
        ["/usr/bin/python3"],
    ],
)
def test_invalid_command(
    tmp_path, environment, command
):
    with pytest.raises(ValueError):
        execution.run_installer_process(
            command,
            cwd=tmp_path,
            env=environment,
        )


@pytest.mark.parametrize(
    "timeout", [0, -1, 1801, True]
)
def test_invalid_timeout(
    tmp_path, environment, timeout
):
    with pytest.raises(ValueError):
        execution.run_installer_process(
            ("/usr/bin/python3",),
            cwd=tmp_path,
            env=environment,
            timeout=timeout,
        )


def test_start_failure(
    tmp_path, environment, monkeypatch
):
    def fail(*args, **kwargs):
        raise OSError("Fixture start failure.")

    monkeypatch.setattr(
        execution.subprocess, "Popen", fail
    )

    with pytest.raises(execution.ProcessExecutionError):
        execution.run_installer_process(
            ("/usr/bin/python3",),
            cwd=tmp_path,
            env=environment,
        )
