"""Offline regression tests for verified archive staging."""

import hashlib
import os
import socket
import stat
import subprocess

import pytest

from app.services.toolchain_manager import local_archive
from app.services.toolchain_manager.local_archive import (
    LocalArchiveError,
    stage_verified_local_archive,
)


@pytest.fixture(autouse=True)
def block_external_access(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("External access is forbidden.")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(os, "system", blocked)


@pytest.fixture
def archive(tmp_path):
    payload = b"SPEEDY_STAGING_REGRESSION_ONLY"
    path = tmp_path / "test.tar.xz"
    path.write_bytes(payload)

    return path, payload, {
        "expected_sha256": hashlib.sha256(payload).hexdigest(),
        "expected_size": len(payload),
    }


def test_verified_private_copy(archive):
    path, payload, args = archive

    with stage_verified_local_archive(path, **args) as result:
        assert result.path != path
        assert result.path.read_bytes() == payload
        assert result.sha256 == args["expected_sha256"]
        assert result.size_bytes == len(payload)
        assert result.verified is True


def test_private_permissions(archive):
    path, _, args = archive

    with stage_verified_local_archive(path, **args) as result:
        assert stat.S_IMODE(
            result.path.stat().st_mode
        ) == 0o400

        assert stat.S_IMODE(
            result.path.parent.stat().st_mode
        ) == 0o700


def test_original_change_after_staging(archive):
    path, payload, args = archive

    with stage_verified_local_archive(path, **args) as result:
        path.write_bytes(b"X" * len(payload))
        assert result.path.read_bytes() == payload


def test_original_removal_after_staging(archive):
    path, payload, args = archive

    with stage_verified_local_archive(path, **args) as result:
        path.unlink()
        assert result.path.read_bytes() == payload


def test_cleanup_after_success(archive):
    path, _, args = archive

    with stage_verified_local_archive(path, **args) as result:
        staged = result.path
        directory = staged.parent

    assert not staged.exists()
    assert not directory.exists()


def test_cleanup_after_consumer_error(archive):
    path, _, args = archive

    with pytest.raises(RuntimeError, match="simulated"):
        with stage_verified_local_archive(path, **args) as result:
            staged = result.path
            directory = staged.parent
            raise RuntimeError("simulated")

    assert not staged.exists()
    assert not directory.exists()


def test_original_preserved(archive):
    path, payload, args = archive

    with stage_verified_local_archive(path, **args):
        pass

    assert path.read_bytes() == payload


def test_invalid_digest_rejected(archive):
    path, _, args = archive
    args["expected_sha256"] = "0" * 64

    with pytest.raises(LocalArchiveError):
        with stage_verified_local_archive(path, **args):
            pytest.fail("Invalid digest accepted.")


def test_symlink_rejected(archive):
    path, _, args = archive
    link = path.parent / "link.tar.xz"
    link.symlink_to(path)

    with pytest.raises((LocalArchiveError, OSError)):
        with stage_verified_local_archive(link, **args):
            pytest.fail("Symlink accepted.")


def test_replacement_between_verification_and_copy(
    archive, monkeypatch
):
    path, payload, args = archive
    original_verify = local_archive.verify_local_archive

    def verify_and_replace(candidate, **kwargs):
        result = original_verify(candidate, **kwargs)

        if Path(candidate) == path:
            replacement = path.with_name("replacement.tar.xz")
            replacement.write_bytes(b"X" * len(payload))
            replacement.replace(path)

        return result

    from pathlib import Path

    monkeypatch.setattr(
        local_archive,
        "verify_local_archive",
        verify_and_replace,
    )

    with pytest.raises(LocalArchiveError):
        with stage_verified_local_archive(path, **args):
            pytest.fail("Replaced archive accepted.")


def test_independent_staging_sessions(archive):
    path, payload, args = archive

    with stage_verified_local_archive(path, **args) as first:
        with stage_verified_local_archive(path, **args) as second:
            assert first.path != second.path
            assert first.path.read_bytes() == payload
            assert second.path.read_bytes() == payload

        assert first.path.exists()
        assert not second.path.exists()


def test_staging_size_limit(archive):
    path, _, args = archive

    with pytest.raises(LocalArchiveError):
        with stage_verified_local_archive(
            path, **args, max_bytes=1
        ):
            pytest.fail("Archive limit bypassed.")
