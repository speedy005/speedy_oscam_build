"""Reserved runtime control paths must never enter restored content."""

import hashlib
import json
import tarfile

import pytest

from installer.backup_inventory import RUNTIME_CONTROL_FILES
from installer.backup_archive_verification import (
    BackupArchiveVerificationError,
    _parse_manifest,
    verify_backup_archive,
)

from tests.test_build_backup_archive_verification import (
    roots,
    valid_archive,
    rewrite_archive,
)


EXPECTED_CONTROLS = {
    ".speedy-update-pending",
    ".speedy-build-station.lock",
    ".speedy-runtime-state",
    ".speedy-restore-journal.json",
    ".speedy-restore-release-pending",
}


def entry(path, kind="file", scope="runtime", target=None):
    return {
        "scope": scope,
        "path": path,
        "kind": kind,
        "size": 0,
        "mode": 0o700 if kind == "directory" else 0o600,
        "sha256": (
            hashlib.sha256(b"").hexdigest()
            if kind == "file" else None
        ),
        "link_target": target,
    }


def manifest(entries=(), excluded=()):
    entries = sorted(
        entries,
        key=lambda item: (item["scope"], item["path"]),
    )

    document = {
        "schema": 1,
        "format": "speedy-oscam-build-backup",
        "hash_algorithm": "sha256",
        "total_bytes": sum(item["size"] for item in entries),
        "file_count": sum(
            item["kind"] == "file" for item in entries
        ),
        "directory_count": sum(
            item["kind"] == "directory" for item in entries
        ),
        "symlink_count": sum(
            item["kind"] == "symlink" for item in entries
        ),
        "excluded": sorted(excluded),
        "entries": entries,
    }

    return (
        json.dumps(
            document,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("ascii")
        + b"\n"
    )


def test_required_controls_registered():
    assert EXPECTED_CONTROLS <= RUNTIME_CONTROL_FILES


@pytest.mark.parametrize("name", sorted(RUNTIME_CONTROL_FILES))
@pytest.mark.parametrize("kind", ["file", "directory", "symlink"])
def test_reserved_entry_rejected(name, kind):
    raw = manifest([
        entry(
            name,
            kind,
            target="settings.json" if kind == "symlink" else None,
        )
    ])

    with pytest.raises(
        BackupArchiveVerificationError,
        match="Reserved runtime control path",
    ):
        _parse_manifest(raw)


@pytest.mark.parametrize("name", sorted(RUNTIME_CONTROL_FILES))
def test_reserved_descendant_rejected(name):
    raw = manifest([
        entry(name, "directory"),
        entry(name + "/fixture"),
    ])

    with pytest.raises(
        BackupArchiveVerificationError,
        match="Reserved runtime control path",
    ):
        _parse_manifest(raw)


@pytest.mark.parametrize("name", sorted(RUNTIME_CONTROL_FILES))
@pytest.mark.parametrize("prefix", ["", "./"])
def test_direct_link_rejected(name, prefix):
    raw = manifest([
        entry("alias", "symlink", target=prefix + name)
    ])

    with pytest.raises(
        BackupArchiveVerificationError,
        match="Reserved runtime control path",
    ):
        _parse_manifest(raw)


@pytest.mark.parametrize("name", sorted(RUNTIME_CONTROL_FILES))
def test_nested_link_rejected(name):
    raw = manifest([
        entry("configs", "directory"),
        entry(
            "configs/alias",
            "symlink",
            target="../" + name,
        ),
    ])

    with pytest.raises(
        BackupArchiveVerificationError,
        match="Reserved runtime control path",
    ):
        _parse_manifest(raw)


@pytest.mark.parametrize("name", sorted(RUNTIME_CONTROL_FILES))
def test_indirect_link_rejected(name):
    raw = manifest([
        entry("a", "symlink", target="b"),
        entry("b", "symlink", target=name),
    ])

    with pytest.raises(
        BackupArchiveVerificationError,
        match="Reserved runtime control path",
    ):
        _parse_manifest(raw)


@pytest.mark.parametrize("name", sorted(RUNTIME_CONTROL_FILES))
def test_link_traversal_rejected(name):
    raw = manifest([
        entry(
            "alias",
            "symlink",
            target=name + "/../settings.json",
        )
    ])

    with pytest.raises(
        BackupArchiveVerificationError,
        match="Reserved runtime control path",
    ):
        _parse_manifest(raw)


@pytest.mark.parametrize("name", sorted(RUNTIME_CONTROL_FILES))
def test_exclusion_metadata_allowed(name):
    document, entries = _parse_manifest(
        manifest(excluded=["runtime/" + name])
    )

    assert not entries
    assert document["excluded"] == ["runtime/" + name]


@pytest.mark.parametrize("name", sorted(RUNTIME_CONTROL_FILES))
def test_nested_user_file_preserved(name):
    document, entries = _parse_manifest(
        manifest([
            entry("backups", "directory"),
            entry("backups/" + name),
        ])
    )

    assert ("runtime", "backups/" + name) in entries


@pytest.mark.parametrize("name", sorted(RUNTIME_CONTROL_FILES))
def test_program_scope_preserved(name):
    document, entries = _parse_manifest(
        manifest([entry(name, scope="program")])
    )

    assert ("program", name) in entries


def test_normal_user_data_preserved():
    document, entries = _parse_manifest(
        manifest([
            entry("settings.json"),
            entry("backups", "directory"),
            entry("backups/oscam.conf"),
            entry(
                "settings-link",
                "symlink",
                target="settings.json",
            ),
        ])
    )

    assert len(entries) == 4


@pytest.mark.parametrize("name", sorted(RUNTIME_CONTROL_FILES))
def test_consistent_manipulated_archive_rejected(
    valid_archive, name
):
    def transform(members):
        document = json.loads(members[0][1])

        for item in document["entries"]:
            if item["scope"] == "runtime":
                assert item["path"] == "settings.json"
                item["path"] = name

        raw = (
            json.dumps(
                document,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("ascii")
            + b"\n"
        )

        members[0] = (members[0][0], raw)
        members[1] = (
            members[1][0],
            (hashlib.sha256(raw).hexdigest() + "\n").encode("ascii"),
        )

        for member, content in members:
            if member.name == "runtime/settings.json":
                member.name = "runtime/" + name

        return members

    rewrite_archive(valid_archive, transform)

    before = valid_archive.read_bytes()

    with pytest.raises(
        BackupArchiveVerificationError,
        match="Reserved runtime control path",
    ):
        verify_backup_archive(
            valid_archive,
            expected_sha256=hashlib.sha256(before).hexdigest(),
        )

    assert valid_archive.read_bytes() == before


def test_regular_archive_still_verified(valid_archive):
    result = verify_backup_archive(valid_archive)

    assert result.member_inventory_verified is True
    assert result.restore_authorized is False
    assert result.extraction_performed is False
