"""Read-only release manifest comparison regression."""

from dataclasses import replace
import hashlib

import pytest

from installer.release_archive import REQUIRED_FILES

from installer.release_manifest import (
    FileRecord,
    ReleaseManifest,
    ManifestError,
    manifest_bytes,
)

from updater.manifest_comparison import (
    compare_release_manifests,
    compare_manifest_documents,
)


def record(path, content):
    return FileRecord(
        path=path,
        size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )


def make_manifest(
    version="1.0.0",
    *,
    extra=(),
):
    files = [
        record(
            path,
            (
                version.encode("ascii") + b"\n"
                if path == "VERSION"
                else path.encode("utf-8")
            ),
        )
        for path in sorted(REQUIRED_FILES)
    ]

    files.extend(extra)

    return ReleaseManifest(
        version=version,
        files=tuple(
            sorted(files, key=lambda item: item.path)
        ),
    )


def assert_not_authorized(result):
    assert result.manifests_validated is True

    for field in (
        "installed_files_verified",
        "release_authentication_verified",
        "network_performed",
        "download_performed",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ):
        assert getattr(result, field) is False


def test_identical_manifests():
    manifest = make_manifest()

    result = compare_release_manifests(
        manifest,
        manifest,
    )

    assert result.version_status == "up_to_date"
    assert result.changed_count == 0
    assert result.unchanged_count == len(manifest.files)
    assert result.size_delta == 0
    assert result.changed_payload_bytes == 0

    assert_not_authorized(result)


def test_added_file():
    old = make_manifest()

    new_file = record(
        "app/update_fixture_new.py",
        b"new content",
    )

    new = make_manifest(extra=(new_file,))

    result = compare_release_manifests(old, new)

    assert result.added == (new_file,)
    assert result.added_count == 1
    assert result.modified_count == 0
    assert result.removed_count == 0
    assert result.added_bytes == new_file.size
    assert result.size_delta == new_file.size

    assert_not_authorized(result)


def test_removed_file():
    old_file = record(
        "app/update_fixture_old.py",
        b"old content",
    )

    old = make_manifest(extra=(old_file,))
    new = make_manifest()

    result = compare_release_manifests(old, new)

    assert result.removed == (old_file,)
    assert result.removed_count == 1
    assert result.removed_bytes == old_file.size
    assert result.size_delta == -old_file.size
    assert result.changed_payload_bytes == 0

    assert_not_authorized(result)


@pytest.mark.parametrize(
    "before,after,size_changed",
    [
        (b"abc", b"xyz", False),
        (b"abc", b"longer", True),
        (b"longer", b"x", True),
        (b"", b"x", True),
        (b"x", b"", True),
    ],
)
def test_modified_file(
    before, after, size_changed
):
    path = "app/update_fixture.py"

    old_file = record(path, before)
    new_file = record(path, after)

    old = make_manifest(extra=(old_file,))
    new = make_manifest(extra=(new_file,))

    result = compare_release_manifests(old, new)

    assert result.modified_count == 1
    assert result.added_count == 0
    assert result.removed_count == 0

    change = result.modified[0]

    assert change.path == path
    assert change.previous == old_file
    assert change.available == new_file
    assert change.size_changed is size_changed
    assert change.checksum_changed is True

    assert result.modified_previous_bytes == len(before)
    assert result.modified_available_bytes == len(after)
    assert result.changed_payload_bytes == len(after)

    assert_not_authorized(result)


def test_size_only_difference():
    old_file = record(
        "app/update_fixture.py",
        b"abc",
    )

    new_file = replace(old_file, size=4)

    result = compare_release_manifests(
        make_manifest(extra=(old_file,)),
        make_manifest(extra=(new_file,)),
    )

    assert result.modified_count == 1
    assert result.modified[0].size_changed is True
    assert result.modified[0].checksum_changed is False

    assert_not_authorized(result)


def test_mixed_changes():
    old = make_manifest(
        extra=(
            record("app/update_old.py", b"old"),
            record("app/update_edit.py", b"abc"),
            record("app/update_keep.py", b"keep"),
        ),
    )

    new = make_manifest(
        extra=(
            record("app/update_new.py", b"new"),
            record("app/update_edit.py", b"changed"),
            record("app/update_keep.py", b"keep"),
        ),
    )

    result = compare_release_manifests(old, new)

    assert result.added_count == 1
    assert result.modified_count == 1
    assert result.removed_count == 1
    assert result.changed_count == 3

    assert result.unchanged_count == (
        len(REQUIRED_FILES) + 1
    )

    assert result.added_bytes == 3
    assert result.removed_bytes == 3
    assert result.modified_previous_bytes == 3
    assert result.modified_available_bytes == 7
    assert result.changed_payload_bytes == 10
    assert result.size_delta == 4

    assert_not_authorized(result)


def test_deterministic_order():
    old = make_manifest(
        extra=(
            record("app/update_z.py", b"old"),
            record("app/update_a.py", b"old"),
        ),
    )

    new = make_manifest(
        extra=(
            record("app/update_z.py", b"new"),
            record("app/update_a.py", b"new"),
        ),
    )

    expected = compare_release_manifests(old, new)

    reordered = compare_release_manifests(
        replace(
            old,
            files=tuple(reversed(old.files)),
        ),
        replace(
            new,
            files=tuple(reversed(new.files)),
        ),
    )

    assert reordered == expected

    assert tuple(
        item.path for item in expected.modified
    ) == (
        "app/update_a.py",
        "app/update_z.py",
    )


@pytest.mark.parametrize(
    "installed,available,status",
    [
        ("1.0.0", "1.1.0", "update_available"),
        ("1.0.0", "1.0.0", "up_to_date"),
        ("1.1.0", "1.0.0", "older_release"),
    ],
)
def test_version_status(
    installed, available, status
):
    result = compare_release_manifests(
        make_manifest(installed),
        make_manifest(available),
    )

    assert result.version_status == status
    assert result.installed_version == installed
    assert result.available_version == available

    assert_not_authorized(result)


def test_manifest_documents():
    old = make_manifest("1.0.0")
    new = make_manifest("1.1.0")

    result = compare_manifest_documents(
        manifest_bytes(old),
        manifest_bytes(new),
    )

    assert result == compare_release_manifests(
        old, new
    )


@pytest.mark.parametrize(
    "side",
    ["installed", "available"],
)
@pytest.mark.parametrize(
    "damage",
    [
        "invalid_type",
        "duplicate",
        "unsafe_path",
        "invalid_checksum",
        "invalid_size",
        "missing_required",
        "case_collision",
        "file_as_directory",
    ],
)
def test_invalid_manifest(side, damage):
    valid = make_manifest()

    if damage == "invalid_type":
        invalid = None

    elif damage == "duplicate":
        invalid = replace(
            valid,
            files=valid.files + (valid.files[0],),
        )

    elif damage == "unsafe_path":
        invalid = replace(
            valid,
            files=valid.files + (
                record("../outside.py", b"x"),
            ),
        )

    elif damage == "invalid_checksum":
        invalid = replace(
            valid,
            files=valid.files + (
                FileRecord(
                    "app/update_fixture.py",
                    1,
                    "invalid",
                ),
            ),
        )

    elif damage == "invalid_size":
        invalid = replace(
            valid,
            files=valid.files + (
                FileRecord(
                    "app/update_fixture.py",
                    -1,
                    "a" * 64,
                ),
            ),
        )

    elif damage == "missing_required":
        invalid = replace(
            valid,
            files=(),
        )

    elif damage == "case_collision":
        invalid = replace(
            valid,
            files=valid.files + (
                record("app/UpdateFixture.py", b"x"),
                record("app/updatefixture.py", b"y"),
            ),
        )

    else:
        invalid = replace(
            valid,
            files=valid.files + (
                record("app/update_fixture", b"x"),
                record("app/update_fixture/a.py", b"y"),
            ),
        )

    with pytest.raises(ManifestError):
        compare_release_manifests(
            invalid if side == "installed" else valid,
            invalid if side == "available" else valid,
        )


@pytest.mark.parametrize(
    "raw",
    [b"", b"invalid", b"{}", b"[]"],
)
def test_invalid_manifest_document(raw):
    with pytest.raises(ManifestError):
        compare_manifest_documents(
            manifest_bytes(make_manifest()),
            raw,
        )


def test_comparison_does_not_mutate_manifests():
    old = make_manifest("1.0.0")
    new = make_manifest("1.1.0")

    old_before = manifest_bytes(old)
    new_before = manifest_bytes(new)

    compare_release_manifests(old, new)

    assert manifest_bytes(old) == old_before
    assert manifest_bytes(new) == new_before
