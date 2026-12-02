"""Tests for read-only OSCam version metadata detection."""

from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

from app.services.build_engine.version_info import read_oscam_version


def test_git_commit_without_executing_config(tmp_path: Path):
    (tmp_path / "config.sh").write_text(
        "#!/bin/sh\\necho THIS_MUST_NOT_RUN\\n",
        encoding="utf-8",
    )
    (tmp_path / ".git").mkdir()

    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        if command == ["git", "rev-parse", "--verify", "HEAD"]:
            return CompletedProcess(
                command,
                0,
                "abcdef0123456789abcdef0123456789abcdef01\n",
                "",
            )
        raise AssertionError(f"Unerwarteter Befehl: {command}")

    with patch(
        "app.services.build_engine.version_info.subprocess.run",
        side_effect=fake_run,
    ):
        result = read_oscam_version(tmp_path)

    assert result == {"revision": None, "commit": "abcdef01"}
    assert commands == [["git", "rev-parse", "--verify", "HEAD"]]


def test_no_git_does_not_execute_config(tmp_path: Path):
    (tmp_path / "config.sh").write_text(
        "#!/bin/sh\\necho THIS_MUST_NOT_RUN\\n",
        encoding="utf-8",
    )

    with patch(
        "app.services.build_engine.version_info.subprocess.run",
        side_effect=AssertionError("Kein Prozess darf gestartet werden."),
    ):
        result = read_oscam_version(tmp_path)

    assert result == {"revision": None, "commit": None}


def test_missing_source_rejected(tmp_path: Path):
    with pytest.raises(ValueError):
        read_oscam_version(tmp_path / "missing")
