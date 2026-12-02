import hashlib
import io
import tarfile

import pytest

from installer import release_archive as module
from installer.release_archive import (
    REQUIRED_FILES,
    RELEASE_ROOT,
    ReleaseArchiveError,
    inspect_release_archive,
)


def create_archive(
    tmp_path,
    *,
    extras=(),
    omitted=(),
):
    path = tmp_path / "release.tar.gz"

    with tarfile.open(path, "w:gz") as archive:
        for name in sorted(REQUIRED_FILES - set(omitted)):
            content = b"test release content"

            member = tarfile.TarInfo(
                RELEASE_ROOT + "/" + name
            )

            member.size = len(content)
            member.mode = 0o644

            archive.addfile(member, io.BytesIO(content))

        for name, kind, mode in extras:
            member = tarfile.TarInfo(name)
            member.type = kind
            member.mode = mode

            if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                member.linkname = "/outside"

            archive.addfile(member)

    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    return path, digest


def test_valid_archive(tmp_path):
    path, digest = create_archive(tmp_path)

    report = inspect_release_archive(path, digest)

    assert report.sha256 == digest
    assert set(report.files) == REQUIRED_FILES
    assert report.extracted_bytes > 0


def test_inspection_does_not_extract(tmp_path):
    path, digest = create_archive(tmp_path)

    inspect_release_archive(path, digest)

    assert list(tmp_path.iterdir()) == [path]


def test_uppercase_digest(tmp_path):
    path, digest = create_archive(tmp_path)

    assert inspect_release_archive(
        path, digest.upper()
    ).sha256 == digest


@pytest.mark.parametrize(
    "digest",
    ["", "invalid", "0" * 63, "z" * 64, None],
)
def test_invalid_digest(tmp_path, digest):
    path, _ = create_archive(tmp_path)

    with pytest.raises(ReleaseArchiveError):
        inspect_release_archive(path, digest)


def test_checksum_mismatch(tmp_path):
    path, _ = create_archive(tmp_path)

    with pytest.raises(
        ReleaseArchiveError,
        match="SHA256 mismatch",
    ):
        inspect_release_archive(path, "0" * 64)


@pytest.mark.parametrize(
    "name",
    [
        "/absolute",
        "../outside",
        "other/file",
        RELEASE_ROOT + "/../outside",
        RELEASE_ROOT + "/app/../../outside",
        RELEASE_ROOT + "/app/./file",
        RELEASE_ROOT + "/app//file",
        RELEASE_ROOT + "/app/" + chr(92) + "file",
        RELEASE_ROOT + "/C:outside",
        RELEASE_ROOT + "/.git/config",
        RELEASE_ROOT + "/.venv/bin/python",
        RELEASE_ROOT + "/.env",
        RELEASE_ROOT + "/.env.secret",
        RELEASE_ROOT + "/data/private",
        RELEASE_ROOT + "/backups/archive",
        RELEASE_ROOT + "/toolchains/file",
        RELEASE_ROOT + "/legacy_archive/file",
        RELEASE_ROOT + "/app/__pycache__/file",
        RELEASE_ROOT + "/app/CON",
        RELEASE_ROOT + "/app/NUL.txt",
        RELEASE_ROOT + "/app/file.",
        RELEASE_ROOT + "/app/file ",
        RELEASE_ROOT + "/app/.speedy-runtime-state",
    ],
)
def test_unsafe_paths(tmp_path, name):
    path, digest = create_archive(
        tmp_path,
        extras=[(name, tarfile.REGTYPE, 0o644)],
    )

    with pytest.raises(ReleaseArchiveError):
        inspect_release_archive(path, digest)


@pytest.mark.parametrize(
    "kind",
    [
        tarfile.SYMTYPE,
        tarfile.LNKTYPE,
        tarfile.FIFOTYPE,
        tarfile.CHRTYPE,
        tarfile.BLKTYPE,
    ],
)
def test_unsupported_entry_types(tmp_path, kind):
    path, digest = create_archive(
        tmp_path,
        extras=[
            (RELEASE_ROOT + "/unsafe", kind, 0o644)
        ],
    )

    with pytest.raises(ReleaseArchiveError):
        inspect_release_archive(path, digest)


@pytest.mark.parametrize("mode", [0o4755, 0o2755, 0o1755])
def test_unsafe_permissions(tmp_path, mode):
    path, digest = create_archive(
        tmp_path,
        extras=[
            (RELEASE_ROOT + "/unsafe", tarfile.REGTYPE, mode)
        ],
    )

    with pytest.raises(ReleaseArchiveError):
        inspect_release_archive(path, digest)


def test_duplicate_entry(tmp_path):
    path, digest = create_archive(
        tmp_path,
        extras=[
            (RELEASE_ROOT + "/VERSION", tarfile.REGTYPE, 0o644)
        ],
    )

    with pytest.raises(ReleaseArchiveError):
        inspect_release_archive(path, digest)


def test_case_collision(tmp_path):
    path, digest = create_archive(
        tmp_path,
        extras=[
            (RELEASE_ROOT + "/APP/file", tarfile.REGTYPE, 0o644)
        ],
    )

    with pytest.raises(ReleaseArchiveError):
        inspect_release_archive(path, digest)


def test_file_as_directory(tmp_path):
    path, digest = create_archive(
        tmp_path,
        extras=[
            (
                RELEASE_ROOT + "/VERSION/child",
                tarfile.REGTYPE,
                0o644,
            )
        ],
    )

    with pytest.raises(ReleaseArchiveError):
        inspect_release_archive(path, digest)


@pytest.mark.parametrize("name", sorted(REQUIRED_FILES))
def test_missing_required_file(tmp_path, name):
    path, digest = create_archive(
        tmp_path,
        omitted=[name],
    )

    with pytest.raises(ReleaseArchiveError):
        inspect_release_archive(path, digest)


@pytest.mark.parametrize(
    "limit",
    [
        "MAX_ARCHIVE_BYTES",
        "MAX_EXTRACTED_BYTES",
        "MAX_FILE_BYTES",
        "MAX_MEMBERS",
    ],
)
def test_resource_limits(tmp_path, monkeypatch, limit):
    path, digest = create_archive(tmp_path)

    monkeypatch.setattr(module, limit, 1)

    with pytest.raises(ReleaseArchiveError):
        inspect_release_archive(path, digest)


def test_archive_symlink_rejected(tmp_path):
    path, digest = create_archive(tmp_path)

    alias = tmp_path / "alias.tar.gz"
    alias.symlink_to(path)

    with pytest.raises(ReleaseArchiveError):
        inspect_release_archive(alias, digest)


def test_invalid_archive(tmp_path):
    path = tmp_path / "invalid.tar.gz"
    path.write_bytes(b"not an archive")

    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    with pytest.raises(ReleaseArchiveError):
        inspect_release_archive(path, digest)
