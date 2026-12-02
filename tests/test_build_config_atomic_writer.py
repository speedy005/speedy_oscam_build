"""Offline tests for atomic configuration replacement."""

import hashlib
import os
import stat

import pytest

from app.services.build_engine import (
    config_atomic_writer as writer,
)

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)


ORIGINAL = "#define WEBIF 1\n"
CANDIDATE = "//#define WEBIF 1\n"
SCRIPT = 'addons="WEBIF"\n'


def sha(text):
    return hashlib.sha256(
        text.encode("utf-8")
    ).hexdigest()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()

    (root / "config.h").write_text(ORIGINAL)
    (root / "config.sh").write_text(SCRIPT)

    return root


def publish(workspace, candidate=CANDIDATE, **overrides):
    options = {
        "expected_sha256": sha(ORIGINAL),
        "expected_rules_sha256": sha(SCRIPT),
        "expected_candidate_sha256": sha(candidate),
    }

    options.update(overrides)

    return writer.replace_configuration_header(
        workspace,
        candidate,
        **options,
    )


def test_atomic_replacement(workspace):
    result = publish(workspace)

    assert result["successful"] is True
    assert result["workspace_modified"] is True

    assert (
        workspace / "config.h"
    ).read_text() == CANDIDATE


def test_script_unchanged(workspace):
    publish(workspace)

    assert (
        workspace / "config.sh"
    ).read_text() == SCRIPT


def test_candidate_checksum(workspace):
    result = publish(workspace)

    assert result["candidate_sha256"] == sha(CANDIDATE)


def test_no_temporary_files(workspace):
    publish(workspace)

    assert sorted(
        item.name for item in workspace.iterdir()
    ) == ["config.h", "config.sh"]


def test_permissions_preserved(workspace):
    header = workspace / "config.h"
    header.chmod(0o640)

    publish(workspace)

    assert stat.S_IMODE(
        header.stat().st_mode
    ) == 0o640


def test_no_change(workspace):
    result = publish(workspace, ORIGINAL)

    assert result["workspace_modified"] is False


def test_original_checksum_changed(workspace):
    with pytest.raises(ConfigEditorError):
        publish(
            workspace,
            expected_sha256="f" * 64,
        )

    assert (
        workspace / "config.h"
    ).read_text() == ORIGINAL


def test_rules_checksum_changed(workspace):
    with pytest.raises(ConfigEditorError):
        publish(
            workspace,
            expected_rules_sha256="f" * 64,
        )

    assert (
        workspace / "config.h"
    ).read_text() == ORIGINAL


def test_candidate_checksum_changed(workspace):
    with pytest.raises(ConfigEditorError):
        publish(
            workspace,
            expected_candidate_sha256="f" * 64,
        )


def test_header_symlink_rejected(workspace, tmp_path):
    external = tmp_path / "external.h"
    external.write_text(ORIGINAL)

    header = workspace / "config.h"
    header.unlink()
    header.symlink_to(external)

    with pytest.raises((OSError, ConfigEditorError)):
        publish(workspace)

    assert external.read_text() == ORIGINAL


def test_script_symlink_rejected(workspace, tmp_path):
    external = tmp_path / "external.sh"
    external.write_text(SCRIPT)

    script = workspace / "config.sh"
    script.unlink()
    script.symlink_to(external)

    with pytest.raises((OSError, ConfigEditorError)):
        publish(workspace)


def test_hardlink_rejected(workspace, tmp_path):
    os.link(
        workspace / "config.h",
        tmp_path / "external.h",
    )

    with pytest.raises(ConfigEditorError):
        publish(workspace)


def test_workspace_symlink_rejected(workspace, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(
        workspace,
        target_is_directory=True,
    )

    with pytest.raises((OSError, ConfigEditorError)):
        publish(alias)


def test_missing_header(workspace):
    (workspace / "config.h").unlink()

    with pytest.raises(FileNotFoundError):
        publish(workspace)


def test_missing_script(workspace):
    (workspace / "config.sh").unlink()

    with pytest.raises(FileNotFoundError):
        publish(workspace)


def test_replace_failure(workspace, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("Simulated replacement failure.")

    monkeypatch.setattr(writer.os, "replace", fail)

    with pytest.raises(OSError):
        publish(workspace)

    assert (
        workspace / "config.h"
    ).read_text() == ORIGINAL

    assert not list(
        workspace.glob(".config-header-*.tmp")
    )


def test_fsync_failure_before_replace(
    workspace,
    monkeypatch,
):
    def fail(*args):
        raise OSError("Simulated fsync failure.")

    monkeypatch.setattr(writer.os, "fsync", fail)

    with pytest.raises(OSError):
        publish(workspace)

    assert (
        workspace / "config.h"
    ).read_text() == ORIGINAL

    assert not list(
        workspace.glob(".config-header-*.tmp")
    )


def test_fsync_failure_after_replace(
    workspace,
    monkeypatch,
):
    original_fsync = os.fsync
    calls = []

    def fail_second(fd):
        calls.append(fd)

        if len(calls) == 2:
            raise OSError("Directory fsync failed.")

        return original_fsync(fd)

    monkeypatch.setattr(
        writer.os,
        "fsync",
        fail_second,
    )

    with pytest.raises(
        ConfigEditorError,
        match="Recovery required",
    ):
        publish(workspace)

    assert (
        workspace / "config.h"
    ).read_text() == CANDIDATE


def test_special_permissions_rejected(workspace):
    (workspace / "config.h").chmod(0o4644)

    with pytest.raises(ConfigEditorError):
        publish(workspace)


def test_other_files_unchanged(workspace):
    extra = workspace / "oscam.c"
    extra.write_text("original source")

    publish(workspace)

    assert extra.read_text() == "original source"


def test_repeated_stale_publication_rejected(workspace):
    publish(workspace)

    with pytest.raises(ConfigEditorError):
        publish(workspace)


def test_crlf_preserved(workspace):
    candidate = "//#define WEBIF 1\r\n"

    publish(workspace, candidate)

    assert (
        workspace / "config.h"
    ).read_bytes() == candidate.encode("utf-8")
