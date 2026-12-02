"""Simulated local archive extraction integration tests."""

import hashlib
import os
import socket
import subprocess
import tarfile

import pytest

from app.services.toolchain_manager import local_extraction
from app.services.toolchain_manager.local_archive import (
    LocalArchiveError,
)


@pytest.fixture(autouse=True)
def block_external_access(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("External access or real extraction forbidden.")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(os, "system", blocked)
    monkeypatch.setattr(tarfile, "open", blocked)
    monkeypatch.setattr(
        local_extraction, "extract_toolchain", blocked
    )


@pytest.fixture
def prepared(tmp_path):
    payload = b"SPEEDY_SIMULATED_EXTRACTION_ONLY"
    archive = tmp_path / "test.tar.xz"
    archive.write_bytes(payload)

    destination = tmp_path / "staging"
    destination.mkdir()

    args = {
        "toolchain_id": "test-toolchain",
        "expected_sha256": hashlib.sha256(payload).hexdigest(),
        "expected_size": len(payload),
    }

    return archive, destination, payload, args


def test_verified_archive_handoff(prepared, monkeypatch):
    archive, destination, payload, args = prepared
    captured = []

    def simulated_extract(candidate, root, **kwargs):
        assert candidate != archive
        assert candidate.read_bytes() == payload
        assert root == destination
        assert kwargs["target_name"] == args["toolchain_id"]
        assert kwargs["strip_components"] == 1

        captured.append(candidate)

        target = root / kwargs["target_name"]
        target.mkdir()
        (target / "simulation.txt").write_text("simulation")

        return {
            "directory": str(target),
            "verified": True,
        }

    monkeypatch.setattr(
        local_extraction,
        "extract_toolchain",
        simulated_extract,
    )

    result = local_extraction.extract_verified_local_archive(
        archive, destination, **args, strip_components=1
    )

    assert result["archive_verified"] is True
    assert result["extraction_verified"] is True
    assert result["installed"] is False
    assert result["source"] == "local_archive"
    assert result["sha256"] == args["expected_sha256"]
    assert len(captured) == 1
    assert not captured[0].exists()
    assert archive.read_bytes() == payload


@pytest.mark.parametrize("override", [
    {"toolchain_id": "../unsafe"},
    {"toolchain_id": "native"},
    {"toolchain_id": "NATIVE"},
    {"toolchain_id": "invalid..name"},
    {"toolchain_id": ""},
    {"expected_sha256": "0" * 64},
    {"expected_size": 0},
    {"strip_components": -1},
    {"strip_components": True},
    {"max_members": 0},
    {"max_members": True},
    {"max_members": 500001},
    {"max_unpacked_bytes": 0},
    {"max_unpacked_bytes": True},
    {"max_archive_bytes": 1},
])
def test_invalid_inputs(prepared, override):
    archive, destination, _, args = prepared

    with pytest.raises(LocalArchiveError):
        local_extraction.extract_verified_local_archive(
            archive,
            destination,
            **{**args, **override},
        )


def test_existing_target_rejected(prepared):
    archive, destination, _, args = prepared
    (destination / args["toolchain_id"]).mkdir()

    with pytest.raises(LocalArchiveError):
        local_extraction.extract_verified_local_archive(
            archive, destination, **args
        )


def test_symlink_destination_rejected(prepared):
    archive, destination, _, args = prepared
    link = destination.parent / "linked-staging"
    link.symlink_to(destination)

    with pytest.raises(LocalArchiveError):
        local_extraction.extract_verified_local_archive(
            archive, link, **args
        )


def test_unverified_result_rejected(prepared, monkeypatch):
    archive, destination, _, args = prepared

    monkeypatch.setattr(
        local_extraction,
        "extract_toolchain",
        lambda *a, **kw: {"verified": False},
    )

    with pytest.raises(LocalArchiveError):
        local_extraction.extract_verified_local_archive(
            archive, destination, **args
        )


def test_extractor_failure_cleanup(prepared, monkeypatch):
    archive, destination, _, args = prepared
    captured = []

    def failed_extract(candidate, *a, **kw):
        captured.append(candidate)
        raise RuntimeError("Simulated extraction failure.")

    monkeypatch.setattr(
        local_extraction,
        "extract_toolchain",
        failed_extract,
    )

    with pytest.raises(RuntimeError, match="Simulated"):
        local_extraction.extract_verified_local_archive(
            archive, destination, **args
        )

    assert len(captured) == 1
    assert not captured[0].exists()
    assert archive.exists()


def test_wrong_result_directory(prepared, monkeypatch):
    archive, destination, _, args = prepared

    monkeypatch.setattr(
        local_extraction,
        "extract_toolchain",
        lambda *a, **kw: {
            "verified": True,
            "directory": str(destination / "unexpected"),
        },
    )

    with pytest.raises(LocalArchiveError):
        local_extraction.extract_verified_local_archive(
            archive, destination, **args
        )
