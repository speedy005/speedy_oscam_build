"""Offline tests for controlled patch process execution."""

from dataclasses import replace
import subprocess
from unittest.mock import Mock

import pytest

from app.services.patch_manager import (
    process_runner as module,
)

from app.services.patch_manager.service import (
    PatchExecutionPlan,
    PatchManagerError,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
)


@pytest.fixture(autouse=True)
def prevent_real_processes(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real process execution forbidden.")

    monkeypatch.setattr(
        subprocess, "run", forbidden
    )

    monkeypatch.setattr(
        subprocess, "Popen", forbidden
    )


@pytest.fixture
def plan(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    (workspace / "oscam.c").write_bytes(
        b"original\n"
    )

    return PatchExecutionPlan(
        name="test.patch",
        workspace=workspace,
        data=(
            b"--- a/oscam.c\n"
            b"+++ b/oscam.c\n"
            b"@@ -1 +1 @@\n"
            b"-original\n"
            b"+patched\n"
        ),
        strip=1,
        binary=False,
    )


def mock_process(
    monkeypatch,
    returncode=0,
    stdout=b"success",
    stderr=b"",
):
    process = Mock(
        return_value=subprocess.CompletedProcess(
            args=[],
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
        )
    )

    monkeypatch.setattr(
        module.subprocess, "run", process
    )

    return process


@pytest.mark.parametrize("strip", [0, 1])
@pytest.mark.parametrize("dry_run", [True, False])
def test_text_patch_command(plan, strip, dry_run):
    plan = replace(plan, strip=strip)

    command = module.build_patch_command(
        plan, dry_run
    )

    assert command[0] == "/usr/bin/patch"
    assert "--batch" in command
    assert "--forward" in command
    assert "--no-backup-if-mismatch" in command
    assert "--reject-file=-" in command
    assert f"-p{strip}" in command

    assert ("--dry-run" in command) == dry_run


@pytest.mark.parametrize("strip", [0, 1])
@pytest.mark.parametrize("dry_run", [True, False])
def test_binary_patch_command(plan, strip, dry_run):
    plan = replace(
        plan, binary=True, strip=strip
    )

    command = module.build_patch_command(
        plan, dry_run
    )

    assert command[0] == "/usr/bin/git"
    assert "apply" in command
    assert "core.hooksPath=/dev/null" in command
    assert f"-p{strip}" in command
    assert command[-1] == "-"

    assert ("--check" in command) == dry_run


@pytest.mark.parametrize("strip", [
    -1, 2, 100, True, "1",
])
def test_invalid_strip_level(plan, strip):
    with pytest.raises(PatchManagerError):
        module.build_patch_command(
            replace(plan, strip=strip),
            True,
        )


@pytest.mark.parametrize("dry_run", [
    None, 1, "true",
])
def test_invalid_dry_run(plan, dry_run):
    with pytest.raises(PatchManagerError):
        module.build_patch_command(
            plan, dry_run
        )


def test_invalid_binary_flag(plan):
    with pytest.raises(PatchManagerError):
        module.build_patch_command(
            replace(plan, binary="yes"),
            True,
        )


def test_clean_environment(monkeypatch):
    for key in [
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_CONFIG_PARAMETERS",
        "GIT_EXTERNAL_DIFF",
        "BASH_ENV",
        "PYTHONPATH",
    ]:
        monkeypatch.setenv(key, "untrusted")

    environment = (
        module.patch_process_environment()
    )

    for key in [
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_CONFIG_PARAMETERS",
        "GIT_EXTERNAL_DIFF",
        "BASH_ENV",
        "PYTHONPATH",
    ]:
        assert key not in environment

    assert environment["PATH"] == "/usr/bin:/bin"
    assert environment["GIT_CONFIG_NOSYSTEM"] == "1"
    assert environment["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert environment["GIT_TERMINAL_PROMPT"] == "0"


def test_controlled_process_arguments(
    plan, monkeypatch
):
    process = mock_process(monkeypatch)

    result = module.run_patch_process(
        plan, True, 30
    )

    args, kwargs = process.call_args

    assert args[0][0] == "/usr/bin/patch"
    assert kwargs["cwd"] == plan.workspace
    assert kwargs["input"] is plan.data
    assert kwargs["shell"] is False
    assert kwargs["check"] is False
    assert kwargs["capture_output"] is True
    assert kwargs["close_fds"] is True
    assert kwargs["start_new_session"] is True
    assert kwargs["timeout"] == 30

    assert kwargs["env"][
        "GIT_CEILING_DIRECTORIES"
    ] == str(plan.workspace.parent)

    assert result.returncode == 0
    assert result.stdout == b"success"


def test_failed_process_result(plan, monkeypatch):
    mock_process(
        monkeypatch,
        returncode=1,
        stderr=b"Rejected hunk",
    )

    result = module.run_patch_process(
        plan, False, 30
    )

    assert result.returncode == 1
    assert result.stderr == b"Rejected hunk"


def test_output_truncated(plan, monkeypatch):
    mock_process(
        monkeypatch,
        stdout=b"x" * 20000,
        stderr=b"y" * 30000,
    )

    result = module.run_patch_process(
        plan, True, 30
    )

    assert len(result.stdout) == 16384
    assert len(result.stderr) == 16384


@pytest.mark.parametrize("timeout", [
    0, -1, 601, True,
    float("inf"), float("nan"),
])
def test_invalid_timeout(plan, timeout):
    with pytest.raises(PatchManagerError):
        module.run_patch_process(
            plan, True, timeout
        )


@pytest.mark.parametrize("data", [
    b"", "not bytes", None,
])
def test_invalid_patch_data(plan, data):
    with pytest.raises(PatchManagerError):
        module.run_patch_process(
            replace(plan, data=data),
            True,
            30,
        )


def test_timeout_error(plan, monkeypatch):
    process = Mock(
        side_effect=subprocess.TimeoutExpired(
            "simulated", 30
        )
    )

    monkeypatch.setattr(
        module.subprocess, "run", process
    )

    with pytest.raises(
        PatchManagerError,
        match="Patch process failed",
    ):
        module.run_patch_process(
            plan, True, 30
        )


def test_missing_executable(plan, monkeypatch):
    process = Mock(
        side_effect=FileNotFoundError(
            "Simulated missing executable"
        )
    )

    monkeypatch.setattr(
        module.subprocess, "run", process
    )

    with pytest.raises(PatchManagerError):
        module.run_patch_process(
            plan, True, 30
        )


def test_unsafe_workspace_before_process(plan):
    (plan.workspace / ".git").mkdir()

    with pytest.raises(PatchTransactionError):
        module.run_patch_process(
            plan, True, 30
        )


def test_unsafe_workspace_after_process(
    plan, monkeypatch
):
    def simulated_process(*args, **kwargs):
        (plan.workspace / "unsafe").symlink_to(
            "/tmp"
        )

        return subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=b"",
            stderr=b"",
        )

    monkeypatch.setattr(
        module.subprocess,
        "run",
        simulated_process,
    )

    with pytest.raises(PatchTransactionError):
        module.run_patch_process(
            plan, False, 30
        )


def test_invalid_plan():
    with pytest.raises(PatchManagerError):
        module.run_patch_process(
            None, True, 30
        )
