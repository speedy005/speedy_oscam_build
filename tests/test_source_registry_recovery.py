"""Isolated integration tests for Git registry commit recovery."""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from app.api.schemas.source import SourceInfo, SourceType
from app.services.source_manager import checkout, registry


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    return result.stdout.strip()


def _prepare_fast_forward(tmp_path: Path):
    source_dir = tmp_path / "managed-sources"
    source_dir.mkdir()
    registry_file = tmp_path / "test-sources.json"

    source_id = "isolierter-reparaturtest"
    remote = tmp_path / "remote.git"
    author = tmp_path / "author"
    destination = source_dir / source_id

    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "init", "-b", "main", str(author))
    _git(author, "config", "user.name", "Speedy Test")
    _git(author, "config", "user.email", "speedy-test@example.invalid")

    file = author / "test.txt"
    file.write_text("Version 1\\n", encoding="utf-8")
    _git(author, "add", "test.txt")
    _git(author, "commit", "-m", "Version 1")
    _git(author, "remote", "add", "origin", str(remote))
    _git(author, "push", "-u", "origin", "main")
    _git(remote, "symbolic-ref", "HEAD", "refs/heads/main")

    _git(tmp_path, "clone", str(remote), str(destination))
    previous_commit = _git(destination, "rev-parse", "HEAD")

    file.write_text("Version 2\\n", encoding="utf-8")
    _git(author, "add", "test.txt")
    _git(author, "commit", "-m", "Version 2")
    _git(author, "push", "origin", "main")

    _git(destination, "fetch", "origin")
    _git(destination, "merge", "--ff-only", "origin/main")
    head_commit = _git(destination, "rev-parse", "HEAD")

    source = SourceInfo(
        id=source_id,
        name="Isolierter Reparaturtest",
        source_type=SourceType.GIT,
        url=str(remote),
        checkout_path=str(destination),
        commit_hash=previous_commit,
        status="ready",
        revision="HEAD",
        source_origin="manual",
    )

    return (
        source_dir,
        registry_file,
        destination,
        source,
        previous_commit,
        head_commit,
    )


def test_registry_recovery_updates_only_stored_commit(tmp_path):
    (
        source_dir,
        registry_file,
        destination,
        source,
        previous_commit,
        head_commit,
    ) = _prepare_fast_forward(tmp_path)

    with (
        patch.object(registry, "REGISTRY_FILE", registry_file),
        patch.object(checkout, "SOURCE_DIR", source_dir),
    ):
        registry._write_registry([source])

        updated = registry.record_source_registry_recovery(
            source.id, previous_commit, head_commit
        )

        assert updated.commit_hash == head_commit
        assert registry._read_registry()[0].commit_hash == head_commit
        assert _git(destination, "rev-parse", "HEAD") == head_commit

        with pytest.raises(registry.SourceRegistryError):
            registry.record_source_registry_recovery(
                source.id, previous_commit, head_commit
            )

        assert registry._read_registry()[0].commit_hash == head_commit


def test_registry_recovery_rejects_dirty_checkout(tmp_path):
    (
        source_dir,
        registry_file,
        destination,
        source,
        previous_commit,
        head_commit,
    ) = _prepare_fast_forward(tmp_path)

    with (
        patch.object(registry, "REGISTRY_FILE", registry_file),
        patch.object(checkout, "SOURCE_DIR", source_dir),
    ):
        registry._write_registry([source])

        (destination / "test.txt").write_text(
            "Lokale Änderung\\n",
            encoding="utf-8",
        )
        assert _git(destination, "status", "--porcelain")

        with pytest.raises(registry.SourceRegistryError):
            registry.record_source_registry_recovery(
                source.id, previous_commit, head_commit
            )

        assert registry._read_registry()[0].commit_hash == previous_commit
        assert _git(destination, "rev-parse", "HEAD") == head_commit
