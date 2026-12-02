"""Independent library archive verification tests."""

import hashlib
import json
import stat
import zipfile

import pytest

from tests.test_library_archive import (
    environment,
    create,
)

from app.services.library_manager.archive_verifier import (
    ArchiveVerificationError,
    verify_library_archive,
)

from app.services.library_manager.library_archive import (
    zip_entry,
)


@pytest.fixture
def package(environment):
    result = create(
        environment,
        approved_libraries=("liba.so", "libb.so"),
    )

    _, destination, _ = environment

    return destination, result


def read_entries(path):
    with zipfile.ZipFile(path) as archive:
        return {
            name: archive.read(name)
            for name in archive.namelist()
        }


def rewrite(path, entries):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in sorted(entries.items()):
            archive.writestr(
                zip_entry(name), data
            )


def update_checksums(entries):
    entries["SHA256SUMS"] = "".join(
        hashlib.sha256(data).hexdigest()
        + "  " + name + chr(10)
        for name, data in sorted(entries.items())
        if name != "SHA256SUMS"
    ).encode("utf-8")


def change_manifest(path, change):
    entries = read_entries(path)

    manifest = json.loads(
        entries["manifest.json"]
    )

    change(manifest)

    entries["manifest.json"] = json.dumps(
        manifest
    ).encode("utf-8")

    update_checksums(entries)
    rewrite(path, entries)


def test_valid_archive(package):
    path, original = package

    result = verify_library_archive(path)

    assert result.valid
    assert result.sha256 == original.sha256
    assert result.library_count == 2
    assert result.included_bytes == (
        original.included_bytes
    )


def test_expected_sha256(package):
    path, original = package

    result = verify_library_archive(
        path,
        expected_sha256=original.sha256,
    )

    assert result.valid


def test_wrong_expected_sha256(package):
    path, _ = package

    with pytest.raises(
        ArchiveVerificationError,
        match="Archive SHA256 mismatch",
    ):
        verify_library_archive(
            path, expected_sha256="0" * 64
        )


def test_manifest_only(environment):
    create(environment)

    _, destination, _ = environment

    result = verify_library_archive(destination)

    assert result.valid
    assert result.library_count == 0


def test_partial_approval(environment):
    create(
        environment,
        approved_libraries=("liba.so",),
    )

    _, destination, _ = environment

    result = verify_library_archive(destination)

    assert result.library_count == 1


def test_corrupted_content(package):
    path, _ = package

    entries = read_entries(path)

    entries["libraries/liba.so"] = b"modified"

    rewrite(path, entries)

    with pytest.raises(
        ArchiveVerificationError,
        match="Content SHA256 mismatch",
    ):
        verify_library_archive(path)


@pytest.mark.parametrize(
    "name",
    [
        "manifest.json",
        "SHA256SUMS",
        "libraries/liba.so",
    ],
)
def test_missing_entry(package, name):
    path, _ = package

    entries = read_entries(path)
    del entries[name]

    rewrite(path, entries)

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(path)


@pytest.mark.parametrize(
    "name",
    [
        "../escape.so",
        "/absolute.so",
        "libraries/../../escape.so",
        "libraries/sub/lib.so",
        "unexpected.txt",
    ],
)
def test_unsafe_path(package, name):
    path, _ = package

    entries = read_entries(path)
    entries[name] = b"unsafe"

    update_checksums(entries)
    rewrite(path, entries)

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(path)


def test_duplicate_entry(package):
    path, _ = package

    with pytest.warns(UserWarning):
        with zipfile.ZipFile(path, "a") as archive:
            archive.writestr(
                zip_entry("manifest.json"),
                b"duplicate",
            )

    with pytest.raises(
        ArchiveVerificationError,
        match="Duplicate ZIP entry",
    ):
        verify_library_archive(path)


def test_casefold_duplicate(package):
    path, _ = package

    entries = read_entries(path)

    entries["libraries/LIBA.SO"] = b"duplicate"

    update_checksums(entries)
    rewrite(path, entries)

    with pytest.raises(
        ArchiveVerificationError,
        match="Duplicate ZIP entry",
    ):
        verify_library_archive(path)


def test_symlink_entry(package):
    path, _ = package

    with zipfile.ZipFile(path, "a") as archive:
        entry = zip_entry("libraries/link.so")

        entry.external_attr = (
            (stat.S_IFLNK | 0o777) << 16
        )

        archive.writestr(entry, b"liba.so")

    with pytest.raises(
        ArchiveVerificationError,
        match="Unsafe ZIP file mode",
    ):
        verify_library_archive(path)


@pytest.mark.parametrize(
    "key,value",
    [
        ("schema_version", 99),
        ("included_count", 999),
        ("included_bytes", 999),
        ("interpreter_included", True),
        ("all_dependencies_included", False),
    ],
)
def test_invalid_manifest(package, key, value):
    path, _ = package

    change_manifest(
        path,
        lambda manifest: manifest.update(
            {key: value}
        ),
    )

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(path)


def test_manifest_sha256_mismatch(package):
    path, _ = package

    def change(manifest):
        manifest["libraries"][0]["sha256"] = (
            "0" * 64
        )

    change_manifest(path, change)

    with pytest.raises(
        ArchiveVerificationError,
        match="Manifest SHA256 mismatch",
    ):
        verify_library_archive(path)


def test_manifest_size_mismatch(package):
    path, _ = package

    def change(manifest):
        manifest["libraries"][0]["size_bytes"] = 1

    change_manifest(path, change)

    with pytest.raises(
        ArchiveVerificationError,
        match="Manifest size mismatch",
    ):
        verify_library_archive(path)


def test_unlisted_library(package):
    path, _ = package

    entries = read_entries(path)

    entries["libraries/extra.so"] = b"extra"

    update_checksums(entries)
    rewrite(path, entries)

    with pytest.raises(
        ArchiveVerificationError,
        match="Unlisted archive library",
    ):
        verify_library_archive(path)


def test_archive_size_limit(package):
    path, _ = package

    with pytest.raises(
        ArchiveVerificationError,
        match="Archive size limit",
    ):
        verify_library_archive(
            path, max_archive_bytes=10
        )


def test_uncompressed_size_limit(package):
    path, _ = package

    with pytest.raises(
        ArchiveVerificationError,
        match="Uncompressed size limit",
    ):
        verify_library_archive(
            path, max_total_bytes=10
        )


def test_entry_limit(package):
    path, _ = package

    with pytest.raises(
        ArchiveVerificationError,
        match="Archive entry limit",
    ):
        verify_library_archive(
            path, max_entries=2
        )


def test_invalid_zip(package):
    path, _ = package

    path.write_bytes(b"not a ZIP archive")

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(path)


def test_symlink_archive(package):
    path, _ = package

    link = path.parent / "linked.zip"
    link.symlink_to(path)

    with pytest.raises(OSError):
        verify_library_archive(link)


@pytest.mark.parametrize(
    "value", [0, -1, True, None, "100"]
)
def test_invalid_limit(package, value):
    path, _ = package

    with pytest.raises(ArchiveVerificationError):
        verify_library_archive(
            path, max_entries=value
        )


def test_serialization(package):
    path, _ = package

    result = verify_library_archive(path).to_dict()

    assert result["valid"] is True
    assert result["library_count"] == 2
    assert len(result["sha256"]) == 64
