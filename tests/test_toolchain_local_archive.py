"""Offline regression tests for local archive verification."""

import hashlib
import os
import socket
import subprocess

import pytest

from app.services.toolchain_manager.local_archive import (
    LocalArchiveError,
    verify_local_archive,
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
    payload = b"SPEEDY_SYNTHETIC_ARCHIVE_TEST"
    path = tmp_path / "test.tar.xz"
    path.write_bytes(payload)

    return path, {
        "expected_sha256": hashlib.sha256(payload).hexdigest(),
        "expected_size": len(payload),
    }


def test_valid_archive(archive):
    path, args = archive
    result = verify_local_archive(path, **args)

    assert result.verified is True
    assert result.path == path
    assert result.filename == path.name
    assert result.sha256 == args["expected_sha256"]
    assert result.size_bytes == args["expected_size"]


def test_uppercase_sha256(archive):
    path, args = archive
    args["expected_sha256"] = args["expected_sha256"].upper()

    result = verify_local_archive(path, **args)

    assert result.sha256 == args["expected_sha256"].lower()


@pytest.mark.parametrize("override", [
    {"expected_sha256": "0" * 64},
    {"expected_sha256": "invalid"},
    {"expected_sha256": None},
    {"expected_size": 0},
    {"expected_size": -1},
    {"expected_size": True},
    {"expected_size": 999},
    {"max_bytes": 1},
    {"max_bytes": 0},
    {"max_bytes": True},
    {"max_bytes": 9 * 1024 ** 3},
])
def test_invalid_parameters(archive, override):
    path, args = archive

    with pytest.raises(LocalArchiveError):
        verify_local_archive(path, **{**args, **override})


def test_missing_archive(archive):
    path, args = archive
    path.unlink()

    with pytest.raises(OSError):
        verify_local_archive(path, **args)


def test_symlink_rejected(archive):
    path, args = archive
    link = path.parent / "link.tar.xz"
    link.symlink_to(path)

    with pytest.raises((LocalArchiveError, OSError)):
        verify_local_archive(link, **args)


def test_directory_rejected(archive):
    path, args = archive
    folder = path.parent / "folder.tar.xz"
    folder.mkdir()

    with pytest.raises((LocalArchiveError, OSError)):
        verify_local_archive(folder, **args)


def test_fifo_rejected(archive):
    path, args = archive
    fifo = path.parent / "fifo.tar.xz"
    os.mkfifo(fifo)

    with pytest.raises((LocalArchiveError, OSError)):
        verify_local_archive(fifo, **args)


@pytest.mark.parametrize("name", [
    "test.zip",
    "test.tar.gz",
    "test..tar.xz",
    "unsafe name.tar.xz",
])
def test_invalid_filename(archive, name):
    path, args = archive
    renamed = path.with_name(name)
    path.rename(renamed)

    with pytest.raises(LocalArchiveError):
        verify_local_archive(renamed, **args)


def test_bz2_filename(archive):
    path, args = archive
    renamed = path.with_suffix(".bz2")
    path.rename(renamed)

    result = verify_local_archive(renamed, **args)

    assert result.verified is True


def test_modified_bytes_rejected(archive):
    path, args = archive
    path.write_bytes(b"X" * args["expected_size"])

    with pytest.raises(LocalArchiveError):
        verify_local_archive(path, **args)


def test_archive_not_modified(archive):
    path, args = archive
    before = path.read_bytes()

    verify_local_archive(path, **args)

    assert path.read_bytes() == before
