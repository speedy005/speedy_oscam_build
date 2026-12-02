"""Offline tests for local toolchain staging transactions."""

import hashlib
import os
import socket
import stat
import subprocess
import tarfile

from pathlib import Path

import pytest

from app.services.toolchain_manager import local_transaction
from app.services.toolchain_manager.local_archive import (
    LocalArchiveError,
)


@pytest.fixture(autouse=True)
def block_external_access(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("External access forbidden.")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(os, "system", blocked)
    monkeypatch.setattr(tarfile, "open", blocked)
    monkeypatch.setattr(
        local_transaction,
        "extract_verified_local_archive",
        blocked,
    )


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    payload = b"SPEEDY_TRANSACTION_SIMULATION"
    archive = tmp_path / "test.tar.xz"
    archive.write_bytes(payload)

    root = tmp_path / "workspace"
    root.mkdir(mode=0o700)

    args = {
        "toolchain_id": "test-toolchain",
        "expected_sha256": hashlib.sha256(payload).hexdigest(),
        "expected_size": len(payload),
    }

    def simulated_extract(candidate, staging, **kwargs):
        target = staging / kwargs["toolchain_id"]
        target.mkdir()
        (target / "simulation.txt").write_text("simulation")

        return {
            "toolchain_id": kwargs["toolchain_id"],
            "directory": str(target),
            "archive_verified": True,
            "extraction_verified": True,
            "installed": False,
            "sha256": kwargs["expected_sha256"].lower(),
            "size_bytes": kwargs["expected_size"],
        }

    monkeypatch.setattr(
        local_transaction,
        "extract_verified_local_archive",
        simulated_extract,
    )

    return archive, root, args


def test_transaction_success(prepared):
    archive, root, args = prepared

    with local_transaction.stage_local_toolchain_transaction(
        archive, root, **args
    ) as result:

        assert result["transaction_staged"] is True
        assert result["installed"] is False
        assert result["installation_authorized"] is False

        workspace = Path(result["transaction_workspace"])
        target = Path(result["directory"])

        assert workspace.parent == root.resolve()
        assert target.is_dir()
        assert stat.S_IMODE(workspace.stat().st_mode) == 0o700

    assert not workspace.exists()
    assert not list(root.iterdir())


def test_consumer_failure_cleanup(prepared):
    archive, root, args = prepared

    with pytest.raises(RuntimeError, match="simulated"):
        with local_transaction.stage_local_toolchain_transaction(
            archive, root, **args
        ):
            raise RuntimeError("simulated")

    assert not list(root.iterdir())
    assert archive.exists()


def test_partial_extraction_cleanup(prepared, monkeypatch):
    archive, root, args = prepared

    def failed_extract(candidate, staging, **kwargs):
        (staging / "partial.txt").write_text("incomplete")
        raise RuntimeError("simulated extraction failure")

    monkeypatch.setattr(
        local_transaction,
        "extract_verified_local_archive",
        failed_extract,
    )

    with pytest.raises(RuntimeError, match="simulated"):
        with local_transaction.stage_local_toolchain_transaction(
            archive, root, **args
        ):
            pytest.fail("Incomplete transaction accepted.")

    assert not list(root.iterdir())


@pytest.mark.parametrize("override", [
    {"archive_verified": False},
    {"extraction_verified": False},
    {"installed": True},
    {"sha256": "0" * 64},
    {"size_bytes": 0},
    {"directory": "/unexpected"},
    {"toolchain_id": "unexpected"},
])
def test_invalid_result_cleanup(prepared, monkeypatch, override):
    archive, root, args = prepared

    original = local_transaction.extract_verified_local_archive

    def invalid_result(*a, **kw):
        return {**original(*a, **kw), **override}

    monkeypatch.setattr(
        local_transaction,
        "extract_verified_local_archive",
        invalid_result,
    )

    with pytest.raises(LocalArchiveError):
        with local_transaction.stage_local_toolchain_transaction(
            archive, root, **args
        ):
            pytest.fail("Invalid result accepted.")

    assert not list(root.iterdir())


def test_unsafe_workspace_rejected(prepared):
    archive, root, args = prepared
    root.chmod(0o777)

    with pytest.raises(LocalArchiveError):
        with local_transaction.stage_local_toolchain_transaction(
            archive, root, **args
        ):
            pytest.fail("Unsafe workspace accepted.")


def test_symlink_workspace_rejected(prepared):
    archive, root, args = prepared
    link = root.parent / "workspace-link"
    link.symlink_to(root)

    with pytest.raises(LocalArchiveError):
        with local_transaction.stage_local_toolchain_transaction(
            archive, link, **args
        ):
            pytest.fail("Symlink workspace accepted.")


def test_independent_transactions(prepared):
    archive, root, args = prepared

    with local_transaction.stage_local_toolchain_transaction(
        archive, root, **args
    ) as first:
        with local_transaction.stage_local_toolchain_transaction(
            archive, root, **args
        ) as second:

            assert first["directory"] != second["directory"]
            assert Path(first["directory"]).is_dir()
            assert Path(second["directory"]).is_dir()

        assert Path(first["directory"]).is_dir()
        assert not Path(second["directory"]).exists()

    assert not list(root.iterdir())
