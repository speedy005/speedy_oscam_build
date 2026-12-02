"""Backup catalog and integrity regression."""

import json
import pytest

from installer.backup_catalog import (
    create_verified_backup,
    inspect_published_backup,
    list_published_backups,
)


@pytest.fixture
def roots(tmp_path):
    result = []

    for name in (
        "program", "runtime", "control", "archives"
    ):
        path = tmp_path / name
        path.mkdir(mode=0o700)
        result.append(path)

    (result[0] / "VERSION").write_text("1.0.0")
    (result[1] / "settings").write_text("original")

    return tuple(result)


def create(roots, reason="manual"):
    return create_verified_backup(
        *roots, reason=reason
    )


def test_empty_catalog(roots):
    assert list_published_backups(roots[3]) == ()


@pytest.mark.parametrize(
    "reason",
    ["manual", "before_update", "before_restore"],
)
def test_verified_catalog(roots, reason):
    entry = create(roots, reason)

    assert entry.status == "verified"
    assert entry.reason == reason
    assert entry.size > 0

    assert list_published_backups(
        roots[3]
    ) == (entry,)

    assert inspect_published_backup(
        roots[3], entry.backup_id
    ) == entry


def test_multiple_backups(roots):
    first = create(roots)
    second = create(roots)

    entries = list_published_backups(roots[3])

    assert len(entries) == 2

    assert {entry.backup_id for entry in entries} == {
        first.backup_id, second.backup_id,
    }


@pytest.mark.parametrize(
    "damage",
    [
        "missing_metadata",
        "invalid_metadata",
        "missing_archive",
        "changed_archive",
        "wrong_checksum",
        "wrong_size",
        "unexpected_file",
        "metadata_symlink",
        "archive_symlink",
        "unsafe_permissions",
    ],
)
def test_invalid_backup_preserved(roots, damage):
    entry = create(roots)

    metadata = entry.directory / "backup.json"

    archive = (
        entry.directory / "speedy-oscam-backup.tar.gz"
    )

    if damage == "missing_metadata":
        metadata.unlink()

    elif damage == "invalid_metadata":
        metadata.write_text("invalid")

    elif damage == "missing_archive":
        archive.unlink()

    elif damage == "changed_archive":
        archive.write_bytes(b"invalid archive")

    elif damage in ("wrong_checksum", "wrong_size"):
        document = json.loads(metadata.read_text())

        if damage == "wrong_checksum":
            document["sha256"] = "0" * 64
        else:
            document["size"] += 1

        metadata.write_text(
            json.dumps(
                document,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ) + "\n"
        )

    elif damage == "unexpected_file":
        (entry.directory / "unexpected").touch()

    elif damage in (
        "metadata_symlink", "archive_symlink"
    ):
        selected = (
            metadata
            if damage == "metadata_symlink"
            else archive
        )

        retained = roots[3] / "retained"
        selected.rename(retained)
        selected.symlink_to(retained)

    else:
        metadata.chmod(0o644)

    before = sorted(
        str(path.relative_to(roots[3]))
        for path in roots[3].rglob("*")
    )

    result = list_published_backups(roots[3])

    assert len(result) == 1
    assert result[0].status == "invalid"
    assert result[0].error

    assert entry.directory.exists()

    assert sorted(
        str(path.relative_to(roots[3]))
        for path in roots[3].rglob("*")
    ) == before


def test_pending_publication(roots):
    pending = roots[3] / ".backup-pending-interrupted"
    pending.mkdir(mode=0o700)

    entries = list_published_backups(roots[3])

    assert len(entries) == 1
    assert entries[0].status == "incomplete"
    assert pending.is_dir()


def test_invalid_backup_does_not_hide_valid(roots):
    first = create(roots)
    second = create(roots)

    (first.directory / "backup.json").unlink()

    entries = list_published_backups(roots[3])

    statuses = {
        entry.backup_id: entry.status
        for entry in entries
    }

    assert statuses[first.backup_id] == "invalid"
    assert statuses[second.backup_id] == "verified"


@pytest.mark.parametrize(
    "backup_id", ["../program", "/", "", None]
)
def test_invalid_backup_identifier(roots, backup_id):
    with pytest.raises(ValueError):
        inspect_published_backup(
            roots[3], backup_id
        )
