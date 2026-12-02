import io
import tarfile

import pytest

from app.services.toolchain_manager_extract import extract_toolchain


def create_archive(path, compression, members):
    mode = {"xz": "w:xz", "bz2": "w:bz2"}[compression]

    with tarfile.open(path, mode) as archive:
        for name, kind, content in members:
            info = tarfile.TarInfo(name)

            if kind == "file":
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            elif kind == "directory":
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = content
                archive.addfile(info)
            elif kind == "hardlink":
                info.type = tarfile.LNKTYPE
                info.linkname = content
                archive.addfile(info)
            elif kind == "fifo":
                info.type = tarfile.FIFOTYPE
                archive.addfile(info)


@pytest.mark.parametrize("compression", ["xz", "bz2"])
def test_valid_archive_is_extracted(tmp_path, compression):
    archive = tmp_path / f"toolchain.tar.{compression}"
    destination = tmp_path / "output"
    payload = b"toolchain test data"

    create_archive(
        archive,
        compression,
        [
            ("bin/compiler", "file", payload),
        ],
    )

    result = extract_toolchain(archive, destination)

    extracted = destination / "toolchain"

    assert (extracted / "bin/compiler").read_bytes() == payload
    assert result["verified"] is True
    assert result["members"] == 1
    assert result["unpacked_bytes"] == len(payload)


def test_path_traversal_is_rejected(tmp_path):
    archive = tmp_path / "toolchain.tar.xz"

    create_archive(
        archive,
        "xz",
        [("../outside.txt", "file", b"malicious")],
    )

    with pytest.raises(ValueError, match="Unsicherer Archivpfad"):
        extract_toolchain(archive, tmp_path / "output")

    assert not (tmp_path / "outside.txt").exists()


def test_absolute_path_is_rejected(tmp_path):
    archive = tmp_path / "toolchain.tar.xz"

    create_archive(
        archive,
        "xz",
        [("/tmp/outside.txt", "file", b"malicious")],
    )

    with pytest.raises(ValueError, match="Unsicherer Archivpfad"):
        extract_toolchain(archive, tmp_path / "output")


def test_escaping_symlink_is_rejected(tmp_path):
    archive = tmp_path / "toolchain.tar.xz"

    create_archive(
        archive,
        "xz",
        [("toolchain/link", "symlink", "../../../../outside")],
    )

    with pytest.raises((ValueError, tarfile.TarError)):
        extract_toolchain(archive, tmp_path / "output")


def test_escaping_hardlink_is_rejected(tmp_path):
    archive = tmp_path / "toolchain.tar.xz"

    create_archive(
        archive,
        "xz",
        [("toolchain/link", "hardlink", "../../outside")],
    )

    with pytest.raises((ValueError, tarfile.TarError)):
        extract_toolchain(archive, tmp_path / "output")


def test_special_files_are_rejected(tmp_path):
    archive = tmp_path / "toolchain.tar.xz"

    create_archive(
        archive,
        "xz",
        [("toolchain/device", "fifo", b"")],
    )

    with pytest.raises(ValueError, match="Nicht unterstützter"):
        extract_toolchain(archive, tmp_path / "output")


def test_unpacked_size_limit_is_enforced(tmp_path):
    archive = tmp_path / "toolchain.tar.xz"

    create_archive(
        archive,
        "xz",
        [("toolchain/data.bin", "file", b"123456789")],
    )

    with pytest.raises(ValueError, match="Entpack-Limit"):
        extract_toolchain(
            archive,
            tmp_path / "output",
            max_unpacked_bytes=4,
        )


def test_target_name_and_strip_components(tmp_path):
    archive = tmp_path / "toolchain.tar.xz"
    create_archive(archive, "xz", [
        ("package/sysroot/bin/compiler", "file", b"compiler"),
    ])
    result = extract_toolchain(
        archive, tmp_path / "output",
        target_name="aarch64_generic", strip_components=2,
    )
    target = tmp_path / "output/aarch64_generic"
    assert (target / "bin/compiler").read_bytes() == b"compiler"
    assert result["extracted_members"] == 1


def test_strip_components_skips_empty_paths(tmp_path):
    archive = tmp_path / "toolchain.tar.xz"
    create_archive(archive, "xz", [
        ("package", "directory", b""),
        ("package/bin/compiler", "file", b"binary"),
    ])
    extract_toolchain(
        archive, tmp_path / "output",
        target_name="test_toolchain", strip_components=1,
    )
    assert (tmp_path / "output/test_toolchain/bin/compiler").read_bytes() == b"binary"


def test_invalid_target_name_is_rejected(tmp_path):
    archive = tmp_path / "toolchain.tar.xz"
    create_archive(archive, "xz", [("bin/compiler", "file", b"binary")])
    with pytest.raises(ValueError, match="Extraktionsziel"):
        extract_toolchain(
            archive, tmp_path / "output", target_name="../outside",
        )


def test_member_count_limit_is_enforced(tmp_path):
    archive = tmp_path / "toolchain.tar.xz"

    create_archive(
        archive,
        "xz",
        [
            ("toolchain/a", "file", b"a"),
            ("toolchain/b", "file", b"b"),
        ],
    )

    with pytest.raises(ValueError, match="zu viele"):
        extract_toolchain(
            archive,
            tmp_path / "output",
            max_members=1,
        )


def test_existing_destination_is_not_overwritten(tmp_path):
    archive = tmp_path / "toolchain.tar.xz"
    destination = tmp_path / "output"
    existing = destination / "toolchain"

    existing.mkdir(parents=True)
    (existing / "important.txt").write_text("keep this")

    create_archive(
        archive,
        "xz",
        [("toolchain/file.txt", "file", b"new data")],
    )

    with pytest.raises(FileExistsError):
        extract_toolchain(archive, destination)

    assert (existing / "important.txt").read_text() == "keep this"


def test_unsupported_archive_format_is_rejected(tmp_path):
    archive = tmp_path / "toolchain.zip"
    archive.write_bytes(b"not a tar archive")

    with pytest.raises(ValueError, match="Archivformat"):
        extract_toolchain(archive, tmp_path / "output")
