"""Persistent backup publication tests."""

import json
from pathlib import Path

import pytest

from installer.backup_publication import publish_backup
from installer.backup_archive_verification import verify_backup_archive


@pytest.fixture
def roots(tmp_path):
    result = []

    for name in ("program", "runtime", "control", "archives"):
        path = tmp_path / name
        path.mkdir(mode=0o700)
        result.append(path)

    (result[0] / "VERSION").write_text("1.0.0")
    (result[1] / "settings").write_text("original")

    return tuple(result)


@pytest.mark.parametrize(
    "reason",
    ["manual", "before_update", "before_restore"],
)
def test_persistent_backup(roots, reason):
    result = publish_backup(*roots, reason=reason)

    assert result.archive.is_file()
    assert result.metadata.is_file()

    verified = verify_backup_archive(result.archive)
    metadata = json.loads(result.metadata.read_text())

    assert verified.sha256 == result.sha256
    assert verified.manifest_sha256 == result.manifest_sha256
    assert metadata["sha256"] == result.sha256
    assert metadata["reason"] == reason
    assert metadata["backup_id"] == result.backup_id
    assert metadata["size"] == result.size

    assert result.archive.stat().st_nlink == 1
    assert result.metadata.stat().st_nlink == 1

    assert (roots[0] / "VERSION").read_text() == "1.0.0"
    assert (roots[1] / "settings").read_text() == "original"

    assert not list(roots[3].glob(".backup-pending-*"))


def test_existing_backup_preserved(roots):
    first = publish_backup(*roots)
    original = first.archive.read_bytes()

    second = publish_backup(*roots)

    assert first.backup_id != second.backup_id
    assert first.archive.read_bytes() == original
    assert second.archive.is_file()


@pytest.mark.parametrize(
    "reason", ["unknown", "", None, 1]
)
def test_invalid_reason(roots, reason):
    with pytest.raises(ValueError):
        publish_backup(*roots, reason=reason)

    assert not list(roots[3].iterdir())


def test_invalid_progress(roots):
    with pytest.raises(ValueError):
        publish_backup(*roots, progress=True)

    assert not list(roots[3].iterdir())


def test_publication_interrupted(roots):
    def progress(phase, completed, total):
        if phase == "backup_publication":
            raise RuntimeError("Simulated interruption")

    with pytest.raises(RuntimeError):
        publish_backup(*roots, progress=progress)

    assert not list(roots[3].iterdir())
    assert (roots[1] / "settings").read_text() == "original"
