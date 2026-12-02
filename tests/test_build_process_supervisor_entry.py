"""Isolated supervisor entry point integration tests."""

import json
import os
import subprocess
import sys
import tempfile

import pytest

from app.core import process_supervisor_entry as module
from app.core.process_subreaper import read_subreaper_state


def run_entry(command):
    with tempfile.TemporaryFile() as report:
        fd = report.fileno()

        with subprocess.Popen(
            [
                sys.executable,
                "-m",
                "app.core.process_supervisor_entry",
                "--report-fd",
                str(fd),
                "--",
                *command,
            ],
            pass_fds=(fd,),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as process:
            try:
                stdout, stderr = process.communicate(
                    timeout=15
                )
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise

            returncode = process.returncode
            supervisor_pid = process.pid

        report.seek(0)
        data = json.loads(report.read())

    assert data["supervisor_pid"] == supervisor_pid

    return returncode, stdout, stderr, data


@pytest.mark.parametrize("code", [0, 1, 7, 23, 255])
def test_main_child_exit_code(code):
    result, stdout, stderr, report = run_entry([
        sys.executable,
        "-c",
        f"raise SystemExit({code})",
    ])

    assert result == 0
    assert report["version"] == 1
    assert report["status"] == "completed"
    assert report["returncode"] == code
    assert report["no_children_remaining"] is True
    assert report["reaped_children"] == []


def test_output_separated_from_report():
    result, stdout, stderr, report = run_entry([
        sys.executable,
        "-c",
        "import sys; print('build-output'); "
        "print('build-error', file=sys.stderr)",
    ])

    assert result == 0
    assert stdout.strip() == "build-output"
    assert stderr.strip() == "build-error"
    assert report["status"] == "completed"


def test_adopted_descendant():
    command = """
import os

pid = os.fork()

if pid == 0:
    os.setsid()
    os._exit(17)

os._exit(0)
"""

    result, _, _, report = run_entry([
        sys.executable, "-c", command
    ])

    assert result == 0
    assert report["returncode"] == 0
    assert report["no_children_remaining"] is True
    assert len(report["reaped_children"]) == 1
    assert report["reaped_children"][0][1] == 17


def test_missing_executable():
    result, _, _, report = run_entry([
        "/nonexistent-speedy-supervisor-executable"
    ])

    assert result == 1
    assert report["status"] == "unresolved"
    assert report["no_children_remaining"] is False
    assert report["error_type"] == "FileNotFoundError"


def test_parent_subreaper_unchanged():
    before = read_subreaper_state()

    result, _, _, report = run_entry([
        sys.executable, "-c", "pass"
    ])

    assert result == 0
    assert report["status"] == "completed"
    assert read_subreaper_state() is before


@pytest.mark.parametrize("fd", [
    None, True, -1, 0, 1, 2,
])
def test_invalid_report_descriptor(fd):
    with pytest.raises(ValueError):
        module.run_supervisor(
            [sys.executable, "-c", "pass"],
            report_fd=fd,
        )


def test_report_descriptor_not_inherited():
    with tempfile.TemporaryFile() as report:
        fd = report.fileno()

        command = (
            "import os; "
            f"assert not os.path.exists('/proc/self/fd/{fd}')"
        )

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "app.core.process_supervisor_entry",
                "--report-fd",
                str(fd),
                "--",
                sys.executable,
                "-c",
                command,
            ],
            pass_fds=(fd,),
            capture_output=True,
            timeout=15,
        )

        assert result.returncode == 0

        report.seek(0)
        data = json.loads(report.read())

        assert data["returncode"] == 0
        assert data["status"] == "completed"


def test_partial_report_writes(monkeypatch):
    output = bytearray()

    def write(fd, payload):
        count = min(3, len(payload))
        output.extend(payload[:count])
        return count

    monkeypatch.setattr(module.os, "write", write)

    module.write_report(10, {"status": "completed"})

    assert json.loads(output) == {
        "status": "completed"
    }


def test_failed_report_write(monkeypatch):
    monkeypatch.setattr(
        module.os, "write", lambda fd, payload: 0
    )

    with pytest.raises(RuntimeError):
        module.write_report(10, {"status": "completed"})
