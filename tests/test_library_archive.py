"""Offline library ZIP archive tests."""

from dataclasses import replace
import hashlib
import json
import zipfile

import pytest

from tests.test_library_snapshot_resolver import (
    synthetic_elf,
)

from app.services.library_manager.snapshot_resolver import (
    resolve_elf_snapshots,
)

from app.services.library_manager.library_archive import (
    LibraryArchiveError,
    create_library_archive,
    validate_name,
)


@pytest.fixture
def environment(tmp_path):
    root = tmp_path / "sysroot"
    root.mkdir()

    binary = tmp_path / "oscam"

    binary.write_bytes(
        synthetic_elf(
            needed=("liba.so", "libb.so"),
        )
    )

    directory = root / "lib"
    directory.mkdir()

    for name in ("liba.so", "libb.so"):
        (directory / name).write_bytes(
            synthetic_elf(soname=name)
        )

    resolution = resolve_elf_snapshots(
        binary, root
    )

    destination = tmp_path / "libraries.zip"

    return resolution, destination, root


def create(environment, **kwargs):
    resolution, destination, _ = environment

    return create_library_archive(
        resolution,
        destination,
        **kwargs,
    )


def read_manifest(destination):
    with zipfile.ZipFile(destination) as archive:
        return json.loads(
            archive.read("manifest.json")
        )


def test_create_archive(environment):
    result = create(
        environment,
        approved_libraries=("liba.so", "libb.so"),
    )

    _, destination, _ = environment

    assert destination.is_file()
    assert result.library_count == 2

    with zipfile.ZipFile(destination) as archive:
        assert archive.testzip() is None

        assert set(archive.namelist()) == {
            "libraries/liba.so",
            "libraries/libb.so",
            "manifest.json",
            "SHA256SUMS",
        }


def test_no_approval_manifest_only(environment):
    result = create(environment)

    _, destination, _ = environment

    assert result.library_count == 0

    with zipfile.ZipFile(destination) as archive:
        assert set(archive.namelist()) == {
            "manifest.json",
            "SHA256SUMS",
        }


def test_partial_approval(environment):
    result = create(
        environment,
        approved_libraries=("liba.so",),
    )

    _, destination, _ = environment

    assert result.library_count == 1

    manifest = read_manifest(destination)

    assert manifest["libraries"][0]["included"]
    assert not manifest["libraries"][1]["included"]

    assert not manifest[
        "all_dependencies_included"
    ]


def test_unknown_approval(environment):
    with pytest.raises(
        LibraryArchiveError,
        match="unknown libraries",
    ):
        create(
            environment,
            approved_libraries=("libmissing.so",),
        )


def test_manifest(environment):
    create(
        environment,
        approved_libraries=("liba.so", "libb.so"),
    )

    _, destination, _ = environment

    manifest = read_manifest(destination)

    assert manifest["schema_version"] == 1
    assert manifest["included_count"] == 2
    assert manifest["all_dependencies_included"]


def test_archive_sha256(environment):
    result = create(environment)

    _, destination, _ = environment

    assert result.sha256 == hashlib.sha256(
        destination.read_bytes()
    ).hexdigest()

    assert result.size_bytes == (
        destination.stat().st_size
    )


def test_internal_checksums(environment):
    create(
        environment,
        approved_libraries=("liba.so", "libb.so"),
    )

    _, destination, _ = environment

    with zipfile.ZipFile(destination) as archive:
        lines = archive.read(
            "SHA256SUMS"
        ).decode().splitlines()

        assert len(lines) == 3

        for line in lines:
            digest, name = line.split("  ", 1)

            assert digest == hashlib.sha256(
                archive.read(name)
            ).hexdigest()


def test_snapshot_bytes_preserved(environment):
    resolution, destination, root = environment

    expected = resolution.libraries[0].snapshot.file.data

    (root / "lib/liba.so").write_bytes(
        b"changed after inspection"
    )

    create(
        environment,
        approved_libraries=("liba.so",),
    )

    with zipfile.ZipFile(destination) as archive:
        assert archive.read(
            "libraries/liba.so"
        ) == expected


def test_corrupted_snapshot(environment):
    resolution, destination, _ = environment

    dependency = resolution.libraries[0]

    file = replace(
        dependency.snapshot.file,
        data=b"corrupted",
    )

    snapshot = replace(
        dependency.snapshot,
        file=file,
    )

    changed = replace(
        resolution,
        libraries=(
            replace(
                dependency,
                snapshot=snapshot,
            ),
        ),
    )

    with pytest.raises(
        LibraryArchiveError,
        match="integrity mismatch",
    ):
        create_library_archive(
            changed,
            destination,
            approved_libraries=("liba.so",),
        )

    assert not destination.exists()


def test_no_overwrite(environment):
    _, destination, _ = environment

    destination.write_bytes(b"existing")

    with pytest.raises(FileExistsError):
        create(environment)

    assert destination.read_bytes() == b"existing"


def test_symlink_destination(environment):
    _, destination, _ = environment

    target = destination.parent / "target"
    target.write_bytes(b"existing")

    destination.symlink_to(target)

    with pytest.raises(FileExistsError):
        create(environment)

    assert target.read_bytes() == b"existing"


def test_symlink_destination_directory(environment):
    resolution, destination, _ = environment

    link = destination.parent / "linked"
    link.symlink_to(destination.parent)

    with pytest.raises(LibraryArchiveError):
        create_library_archive(
            resolution,
            link / "libraries.zip",
        )


def test_invalid_extension(environment):
    resolution, destination, _ = environment

    with pytest.raises(LibraryArchiveError):
        create_library_archive(
            resolution,
            destination.with_suffix(".tar"),
        )


def test_archive_size_limit(environment):
    with pytest.raises(
        LibraryArchiveError,
        match="byte limit",
    ):
        create(
            environment,
            approved_libraries=("liba.so",),
            max_total_bytes=100,
        )


@pytest.mark.parametrize(
    "value", [0, -1, True, None, "100"]
)
def test_invalid_size_limit(environment, value):
    with pytest.raises(LibraryArchiveError):
        create(
            environment,
            max_total_bytes=value,
        )


@pytest.mark.parametrize(
    "name",
    [
        "../liba.so",
        "/liba.so",
        "lib/a.so",
        "",
        "..",
        ".",
        None,
        "lib" + chr(92) + "a.so",
    ],
)
def test_unsafe_filename(name):
    with pytest.raises(LibraryArchiveError):
        validate_name(name)


def test_reproducible_archive(environment):
    resolution, destination, _ = environment

    first = create(
        environment,
        approved_libraries=("liba.so",),
    )

    second = create_library_archive(
        resolution,
        destination.parent / "second.zip",
        approved_libraries=("liba.so",),
    )

    assert first.sha256 == second.sha256


def test_temporary_file_cleanup(environment):
    create(environment)

    _, destination, _ = environment

    assert not list(
        destination.parent.glob(
            ".library-archive-*"
        )
    )


def test_serialization(environment):
    result = create(environment).to_dict()

    assert result["filename"] == "libraries.zip"
    assert len(result["sha256"]) == 64
    assert result["library_count"] == 0


def test_invalid_resolution(environment):
    _, destination, _ = environment

    with pytest.raises(LibraryArchiveError):
        create_library_archive(
            None, destination
        )


def test_invalid_approval_type(environment):
    with pytest.raises(LibraryArchiveError):
        create(
            environment,
            approved_libraries="liba.so",
        )
