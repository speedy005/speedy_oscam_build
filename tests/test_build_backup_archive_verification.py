import gzip
import hashlib
import io
import json
import os
import tarfile

import pytest

from installer import backup_archive_verification as module

from installer.backup_archive import (
    prepare_backup_archive,
)

from installer.backup_archive_verification import (
    BackupArchiveVerificationError,
    verify_backup_archive,
)


@pytest.fixture
def roots(tmp_path):
    result = tuple(
        tmp_path / name
        for name in (
            "program",
            "runtime",
            "control",
            "archives",
        )
    )

    for root in result:
        root.mkdir(mode=0o700)

    return result


def write_file(root, relative, content=b"fixture"):
    path = root / relative
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    path.write_bytes(content)
    return path


def save_archive(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)
    return path


@pytest.fixture
def valid_archive(roots):
    write_file(
        roots[0],
        "VERSION",
        b"1.0.0",
    )

    write_file(
        roots[1],
        "settings.json",
        b"settings",
    )

    with prepare_backup_archive(*roots) as result:
        raw = result.path.read_bytes()

    return save_archive(
        roots[3] / "fixture.tar.gz",
        raw,
    )


def rewrite_archive(path, transform):
    with tarfile.open(path, "r:gz") as archive:
        members = []

        for member in archive:
            content = None

            if member.isfile():
                content = archive.extractfile(
                    member
                ).read()

            members.append((member, content))

    members = transform(members)

    output = io.BytesIO()

    with tarfile.open(
        fileobj=output,
        mode="w:gz",
        format=tarfile.PAX_FORMAT,
    ) as archive:

        for member, content in members:
            if content is not None:
                member.size = len(content)

            archive.addfile(
                member,
                io.BytesIO(content)
                if content is not None
                else None,
            )

    return save_archive(
        path,
        output.getvalue(),
    )


def change_manifest(path, transform):
    def change(members):
        document = json.loads(members[0][1])

        transform(document)

        raw = (
            json.dumps(
                document,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("ascii")
            + b"\n"
        )

        members[0] = (
            members[0][0],
            raw,
        )

        members[1] = (
            members[1][0],
            (
                hashlib.sha256(raw).hexdigest()
                + "\n"
            ).encode("ascii"),
        )

        return members

    return rewrite_archive(path, change)


def test_valid_archive(valid_archive):
    result = verify_backup_archive(valid_archive)

    assert result.file_count == 2
    assert result.total_bytes == 13
    assert result.member_hashes_verified is True
    assert result.member_inventory_verified is True


def test_empty_archive(roots):
    with prepare_backup_archive(*roots) as prepared:
        result = verify_backup_archive(
            prepared.path,
            expected_sha256=prepared.sha256,
            expected_manifest_sha256=(
                prepared.manifest_sha256
            ),
        )

        assert result.file_count == 0
        assert result.external_digest_verified is True


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\x00\xff",
        b"x" * 131072,
        b"x" * 131073,
        b"x" * 524288,
    ],
)
def test_binary_contents(roots, content):
    write_file(
        roots[1],
        "support/binaries/oscam",
        content,
    )

    with prepare_backup_archive(*roots) as prepared:
        result = verify_backup_archive(
            prepared.path,
            expected_sha256=prepared.sha256,
        )

        assert result.total_bytes == len(content)


def test_unicode_and_links(roots):
    write_file(
        roots[1],
        "profiles/Übersicht.json",
    )

    (roots[1] / "alias").symlink_to(
        "profiles/Übersicht.json"
    )

    with prepare_backup_archive(*roots) as prepared:
        result = verify_backup_archive(
            prepared.path
        )

        assert result.symlink_count == 1
        assert result.directory_count == 1


def test_external_checksum(valid_archive):
    digest = hashlib.sha256(
        valid_archive.read_bytes()
    ).hexdigest()

    result = verify_backup_archive(
        valid_archive,
        expected_sha256=digest,
    )

    assert result.sha256 == digest
    assert result.external_digest_verified is True


@pytest.mark.parametrize(
    "field",
    [
        "expected_sha256",
        "expected_manifest_sha256",
    ],
)
def test_wrong_external_checksum(
    valid_archive, field
):
    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(
            valid_archive,
            **{field: "0" * 64},
        )


@pytest.mark.parametrize(
    "digest",
    ["", "abc", "A" * 64, True, 123],
)
def test_invalid_checksum(valid_archive, digest):
    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(
            valid_archive,
            expected_sha256=digest,
        )


def test_modified_file(valid_archive):
    def change(members):
        member, _ = members[-1]
        members[-1] = (member, b"modified")
        return members

    rewrite_archive(valid_archive, change)

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_modified_manifest_checksum(valid_archive):
    def change(members):
        members[1] = (
            members[1][0],
            b"0" * 64 + b"\n",
        )

        return members

    rewrite_archive(valid_archive, change)

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema", 2),
        ("schema", True),
        ("format", "unknown"),
        ("hash_algorithm", "md5"),
        ("file_count", 999),
        ("total_bytes", -1),
        ("directory_count", True),
        ("symlink_count", 5),
    ],
)
def test_invalid_manifest_fields(
    valid_archive, field, value
):
    change_manifest(
        valid_archive,
        lambda document: document.update(
            {field: value}
        ),
    )

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


@pytest.mark.parametrize(
    "relative",
    [
        "../escape",
        "/absolute",
        "a/../../escape",
        "a//file",
        "a\\file",
        "a/./file",
        "bad\nname",
    ],
)
def test_unsafe_manifest_paths(
    valid_archive, relative
):
    def change(document):
        document["entries"][0]["path"] = relative

    change_manifest(valid_archive, change)

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_duplicate_manifest_entry(valid_archive):
    def change(document):
        document["entries"].append(
            document["entries"][0].copy()
        )

    change_manifest(valid_archive, change)

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_duplicate_archive_member(valid_archive):
    rewrite_archive(
        valid_archive,
        lambda members: members + [members[-1]],
    )

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_missing_archive_member(valid_archive):
    rewrite_archive(
        valid_archive,
        lambda members: members[:-1],
    )

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_additional_archive_member(valid_archive):
    def change(members):
        member = tarfile.TarInfo(
            "runtime/unexpected"
        )
        member.mode = 0o600

        return members + [(member, b"extra")]

    rewrite_archive(valid_archive, change)

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


@pytest.mark.parametrize(
    "mode",
    [0o777, 0o4755, 0o000],
)
def test_changed_permissions(valid_archive, mode):
    def change(members):
        members[-1][0].mode = mode
        return members

    rewrite_archive(valid_archive, change)

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


@pytest.mark.parametrize(
    "kind",
    [
        tarfile.FIFOTYPE,
        tarfile.CHRTYPE,
        tarfile.BLKTYPE,
        tarfile.LNKTYPE,
        tarfile.SYMTYPE,
    ],
)
def test_unexpected_member_types(
    valid_archive, kind
):
    def change(members):
        member = members[-1][0]
        member.type = kind
        member.size = 0

        members[-1] = (member, None)

        return members

    rewrite_archive(valid_archive, change)

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


@pytest.mark.parametrize(
    "target",
    [
        "/etc/passwd",
        "../../outside",
        "../outside",
    ],
)
def test_unsafe_link_targets(target):
    with pytest.raises(
        BackupArchiveVerificationError
    ):
        module._resolve_link([], target)


def test_symlink_chain_escape():
    entries = {
        ("runtime", "a"): {
            "kind": "symlink",
            "link_target": ".",
        },
        ("runtime", "b"): {
            "kind": "symlink",
            "link_target": "a/../outside",
        },
    }

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        module._verify_links(entries)


def test_symlink_cycle():
    entries = {
        ("runtime", "a"): {
            "kind": "symlink",
            "link_target": "b",
        },
        ("runtime", "b"): {
            "kind": "symlink",
            "link_target": "a",
        },
    }

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        module._verify_links(entries)


@pytest.mark.parametrize(
    "removed",
    [1, 4, 8, 32],
)
def test_truncated_gzip(valid_archive, removed):
    raw = valid_archive.read_bytes()

    valid_archive.write_bytes(
        raw[:-removed]
    )

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_corrupted_gzip_crc(valid_archive):
    raw = bytearray(
        valid_archive.read_bytes()
    )

    raw[-8] ^= 0xFF

    valid_archive.write_bytes(raw)

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_trailing_data(valid_archive):
    raw = gzip.decompress(
        valid_archive.read_bytes()
    )

    valid_archive.write_bytes(
        gzip.compress(raw + b"unexpected")
    )

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_invalid_archive(valid_archive):
    valid_archive.write_bytes(
        b"not an archive"
    )

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


@pytest.mark.parametrize(
    "mode",
    [0o644, 0o666, 0o777],
)
def test_unsafe_archive_permissions(
    valid_archive, mode
):
    valid_archive.chmod(mode)

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_archive_hardlink(valid_archive):
    alias = valid_archive.with_name("alias.tar.gz")
    alias.hardlink_to(valid_archive)

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_archive_symlink(valid_archive):
    alias = valid_archive.with_name("alias.tar.gz")
    alias.symlink_to(valid_archive)

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(alias)


def test_archive_size_limit(
    valid_archive, monkeypatch
):
    monkeypatch.setattr(
        module,
        "MAX_ARCHIVE_BYTES",
        1,
    )

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_content_size_limit(
    valid_archive, monkeypatch
):
    monkeypatch.setattr(
        module,
        "MAX_CONTENT_BYTES",
        1,
    )

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(valid_archive)


def test_progress(valid_archive):
    events = []

    verify_backup_archive(
        valid_archive,
        progress=lambda *event: events.append(event),
    )

    assert events == [
        ("backup_archive_verification", 0, 2),
        ("backup_archive_verification", 1, 2),
        ("backup_archive_verification", 2, 2),
    ]


def test_archive_changed_during_verification(
    valid_archive,
):
    def progress(stage, completed, total):
        if completed == total:
            with valid_archive.open("ab") as stream:
                stream.write(b"unexpected")

    with pytest.raises(
        BackupArchiveVerificationError
    ):
        verify_backup_archive(
            valid_archive,
            progress=progress,
        )


def test_no_extraction(
    valid_archive, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail("Extraction prohibited.")

    monkeypatch.setattr(
        tarfile.TarFile,
        "extract",
        forbidden,
    )

    monkeypatch.setattr(
        tarfile.TarFile,
        "extractall",
        forbidden,
    )

    before = valid_archive.read_bytes()

    verify_backup_archive(valid_archive)

    assert valid_archive.read_bytes() == before


def test_authorizations_disabled(valid_archive):
    result = verify_backup_archive(valid_archive)

    assert result.archive_hash_verified is True
    assert result.manifest_hash_verified is True
    assert result.member_hashes_verified is True
    assert result.external_digest_verified is False
    assert result.authenticity_verified is False
    assert result.extraction_performed is False
    assert result.publication_authorized is False
    assert result.restore_authorized is False
    assert result.network_authorized is False


def test_no_execution_or_network(
    valid_archive, monkeypatch
):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        pytest.fail("Execution or network prohibited.")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    verify_backup_archive(valid_archive)
