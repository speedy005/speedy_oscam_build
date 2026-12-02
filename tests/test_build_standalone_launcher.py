from pathlib import Path
import os
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
START = ROOT / "start.sh"


@pytest.fixture
def isolated_launcher(tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("Bash unavailable")

    target = tmp_path / "Speedy Build"
    target.mkdir()
    shutil.copyfile(START, target / "start.sh")
    return target


def run_launcher(root, *args, env=None):
    return subprocess.run(
        ["bash", str(root / "start.sh"), *args],
        cwd=root.parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )


def create_fake_python(root, body):
    executable = root / ".venv" / "bin" / "python"
    executable.parent.mkdir(parents=True)

    body = body.replace(chr(92) + "n", chr(10))
    script = "#!/usr/bin/env bash" + chr(10) + body

    executable.write_text(script, encoding="utf-8")
    executable.chmod(0o700)

    assert executable.read_bytes().splitlines()[0] == (
        b"#!/usr/bin/env bash"
    )

    return executable


def test_start_script_exists():
    assert START.is_file()


def test_start_script_syntax():
    if shutil.which("bash") is None:
        pytest.skip("Bash unavailable")
    result = subprocess.run(
        ["bash", "-n", str(START)],
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0


def test_missing_environment_is_rejected(isolated_launcher):
    result = run_launcher(isolated_launcher)
    assert result.returncode == 20
    assert "installation incomplete" in result.stderr


def test_uses_own_python(isolated_launcher):
    create_fake_python(
        isolated_launcher,
        'printf "%s\\n" "$@"\\n',
    )
    result = run_launcher(isolated_launcher)
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["-m", "app"]


def test_diagnostic_arguments_forwarded(isolated_launcher):
    create_fake_python(
        isolated_launcher,
        'printf "%s\\n" "$@"\\n',
    )
    result = run_launcher(isolated_launcher, "--diagnose")
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        "-m", "app", "--diagnose"
    ]


def test_program_working_directory(isolated_launcher):
    create_fake_python(isolated_launcher, 'pwd -P\\n')
    result = run_launcher(isolated_launcher)
    assert result.returncode == 0
    assert result.stdout.strip() == str(isolated_launcher.resolve())


def test_exit_code_forwarded(isolated_launcher):
    create_fake_python(isolated_launcher, "exit 42\\n")
    assert run_launcher(isolated_launcher).returncode == 42


def test_python_environment_isolated(isolated_launcher):
    create_fake_python(
        isolated_launcher,
        'printf "%s\\n" "${PYTHONPATH-unset}" '
        '"${PYTHONHOME-unset}" "$PYTHONNOUSERSITE"\\n',
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = "/foreign/python"
    env["PYTHONHOME"] = "/foreign/home"

    result = run_launcher(isolated_launcher, env=env)

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["unset", "unset", "1"]


def test_non_executable_python_rejected(isolated_launcher):
    executable = create_fake_python(
        isolated_launcher,
        "exit 0\\n",
    )
    executable.chmod(0o600)
    assert run_launcher(isolated_launcher).returncode == 20


def test_arguments_preserved_without_shell_evaluation(isolated_launcher):
    create_fake_python(
        isolated_launcher,
        'printf "%s\\n" "$@"\\n',
    )
    argument = "$(touch unexpected-file)"
    result = run_launcher(isolated_launcher, argument)
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["-m", "app", argument]
    assert not (isolated_launcher / "unexpected-file").exists()
