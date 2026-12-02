"""Offline archive tests using simulated evidence."""

import json
import os
from dataclasses import dataclass, replace
from unittest.mock import Mock

import pytest

from app.core import process_archive as archive


BUILD_ID = "a" * 32
TOKEN = "b" * 64


@dataclass(frozen=True)
class Reservation:
    build_id: str = BUILD_ID
    token: str = TOKEN


@dataclass(frozen=True)
class Registration:
    pid: int = 12345


@dataclass(frozen=True)
class Completion:
    status: str = "child_reaped"
    returncode: int = 0
    descendants_verified: bool = False


@pytest.fixture
def evidence(monkeypatch):
    reservation = Mock(
        return_value=Reservation()
    )
    registration = Mock(
        return_value=Registration()
    )
    completion = Mock(
        return_value=Completion()
    )

    monkeypatch.setattr(
        archive, "read_record_at", reservation
    )
    monkeypatch.setattr(
        archive, "read_registration_at", registration
    )
    monkeypatch.setattr(
        archive, "read_completion_at", completion
    )

    return reservation, registration, completion


def archive_path(root):
    return root / archive.archive_name(
        BUILD_ID, TOKEN
    )


@pytest.mark.parametrize(
    "returncode", [0, 1, 7, 125, -9, -15]
)
def test_archive_confirmed_completion(
    tmp_path, evidence, returncode
):
    evidence[2].return_value = Completion(
        returncode=returncode
    )

    name = archive.archive_completed_process(
        tmp_path, BUILD_ID
    )

    path = tmp_path / name
    data = json.loads(path.read_text())

    assert path == archive_path(tmp_path)
    assert data["schema"] == 1
    assert data["reservation"]["token"] == TOKEN
    assert data["registration"]["pid"] == 12345
    assert data["completion"]["returncode"] == returncode
    assert data["descendants_verified"] is False
    assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("index", [0, 1, 2])
def test_missing_evidence_blocks_archive(
    tmp_path, evidence, index
):
    evidence[index].return_value = None

    with pytest.raises(archive.ProcessArchiveError):
        archive.archive_completed_process(
            tmp_path, BUILD_ID
        )

    assert not list(tmp_path.iterdir())


def test_unresolved_completion_not_archived(
    tmp_path, evidence
):
    evidence[2].return_value = Completion(
        status="unresolved",
        returncode=None,
    )

    with pytest.raises(archive.ProcessArchiveError):
        archive.archive_completed_process(
            tmp_path, BUILD_ID
        )

    assert not list(tmp_path.iterdir())


def test_descendant_claim_not_accepted(
    tmp_path, evidence
):
    evidence[2].return_value = Completion(
        descendants_verified=True
    )

    with pytest.raises(archive.ProcessArchiveError):
        archive.archive_completed_process(
            tmp_path, BUILD_ID
        )


def test_identical_archive_reused(tmp_path, evidence):
    archive.archive_completed_process(
        tmp_path, BUILD_ID
    )

    path = archive_path(tmp_path)
    before = path.stat()

    archive.archive_completed_process(
        tmp_path, BUILD_ID
    )

    after = path.stat()

    assert before.st_ino == after.st_ino
    assert before.st_mtime_ns == after.st_mtime_ns


@pytest.mark.parametrize(
    "content", [b"", b"partial", b"{}", b"conflict"]
)
def test_existing_archive_never_overwritten(
    tmp_path, evidence, content
):
    path = archive_path(tmp_path)
    path.write_bytes(content)
    path.chmod(0o600)

    with pytest.raises(archive.ProcessArchiveError):
        archive.archive_completed_process(
            tmp_path, BUILD_ID
        )

    assert path.read_bytes() == content


def test_symlink_rejected(tmp_path, evidence):
    target = tmp_path / "target"
    target.write_bytes(b"unchanged")

    archive_path(tmp_path).symlink_to(target)

    with pytest.raises(archive.ProcessArchiveError):
        archive.archive_completed_process(
            tmp_path, BUILD_ID
        )

    assert target.read_bytes() == b"unchanged"


def test_hardlink_rejected(tmp_path, evidence):
    archive.archive_completed_process(
        tmp_path, BUILD_ID
    )

    os.link(
        archive_path(tmp_path),
        tmp_path / "second-link",
    )

    with pytest.raises(archive.ProcessArchiveError):
        archive.archive_completed_process(
            tmp_path, BUILD_ID
        )


def test_unsafe_permissions_rejected(
    tmp_path, evidence
):
    archive.archive_completed_process(
        tmp_path, BUILD_ID
    )

    archive_path(tmp_path).chmod(0o644)

    with pytest.raises(archive.ProcessArchiveError):
        archive.archive_completed_process(
            tmp_path, BUILD_ID
        )


def test_original_evidence_preserved(
    tmp_path, evidence
):
    originals = {}

    for suffix in (
        ".json", ".registered.json", ".completed.json"
    ):
        path = tmp_path / (
            ".speedy-process-" + BUILD_ID + suffix
        )
        path.write_bytes(b"original evidence")
        originals[path] = path.stat().st_mtime_ns

    archive.archive_completed_process(
        tmp_path, BUILD_ID
    )

    for path, mtime in originals.items():
        assert path.read_bytes() == b"original evidence"
        assert path.stat().st_mtime_ns == mtime


def test_changed_evidence_blocks_success(
    tmp_path, evidence
):
    evidence[2].side_effect = [
        Completion(),
        Completion(returncode=1),
    ]

    with pytest.raises(archive.ProcessArchiveError):
        archive.archive_completed_process(
            tmp_path, BUILD_ID
        )

    assert archive_path(tmp_path).exists()


def test_fsync_failure_blocks_success(
    tmp_path, evidence, monkeypatch
):
    monkeypatch.setattr(
        archive.os,
        "fsync",
        Mock(side_effect=OSError("Storage failure")),
    )

    with pytest.raises(archive.ProcessArchiveError):
        archive.archive_completed_process(
            tmp_path, BUILD_ID
        )


def test_zero_write_blocks_success(
    tmp_path, evidence, monkeypatch
):
    monkeypatch.setattr(
        archive.os, "write", Mock(return_value=0)
    )

    with pytest.raises(archive.ProcessArchiveError):
        archive.archive_completed_process(
            tmp_path, BUILD_ID
        )


@pytest.mark.parametrize(
    "token",
    ["", "a" * 63, "A" * 64, "/" * 64, None, True],
)
def test_invalid_archive_token(token):
    with pytest.raises(archive.ProcessArchiveError):
        archive.archive_name(BUILD_ID, token)


def test_different_tokens_use_different_archives():
    assert archive.archive_name(
        BUILD_ID, "b" * 64
    ) != archive.archive_name(
        BUILD_ID, "c" * 64
    )
