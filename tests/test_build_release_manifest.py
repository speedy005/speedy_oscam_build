import hashlib
import json
from dataclasses import replace

import pytest

from installer import release_archive as policy
from installer import release_manifest as module
from installer.release_manifest import (
    FileRecord,
    ManifestError,
    create_manifest,
    manifest_bytes,
    parse_manifest,
    compare_manifests,
    validate_manifest,
    verify_manifest,
)


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "release"
    root.mkdir()

    for name in policy.REQUIRED_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)

        path.write_bytes(
            b"0.1.0" + bytes([10])
            if name == "VERSION"
            else b"release content"
        )

    return root


def test_complete_inventory(release):
    manifest = create_manifest(release)

    assert manifest.version == "0.1.0"
    assert {item.path for item in manifest.files} == (
        policy.REQUIRED_FILES
    )


def test_individual_checksums(release):
    manifest = create_manifest(release)

    for item in manifest.files:
        content = (release / item.path).read_bytes()

        assert item.size == len(content)
        assert item.sha256 == hashlib.sha256(
            content
        ).hexdigest()


def test_deterministic_serialization(release):
    manifest = create_manifest(release)

    reversed_manifest = replace(
        manifest,
        files=tuple(reversed(manifest.files)),
    )

    assert manifest_bytes(manifest) == manifest_bytes(
        reversed_manifest
    )


def test_roundtrip(release):
    manifest = create_manifest(release)

    assert parse_manifest(
        manifest_bytes(manifest)
    ) == manifest


def test_unchanged_release(release):
    manifest = create_manifest(release)
    result = compare_manifests(manifest, manifest)

    assert not result["added"]
    assert not result["removed"]
    assert not result["changed"]
    assert len(result["unchanged"]) == len(manifest.files)


def test_added_changed_removed(release):
    old_file = release / "old.py"
    old_file.write_bytes(b"old")

    previous = create_manifest(release)

    old_file.unlink()
    (release / "new.py").write_bytes(b"new")
    (release / "app/main.py").write_bytes(b"changed")
    (release / "VERSION").write_bytes(
        b"0.2.0" + bytes([10])
    )

    current = create_manifest(release)
    result = compare_manifests(previous, current)

    assert result["added"] == ("new.py",)
    assert result["removed"] == ("old.py",)
    assert result["changed"] == (
        "VERSION",
        "app/main.py",
    )
    assert result["previous_version"] == "0.1.0"
    assert result["current_version"] == "0.2.0"


def test_successful_verification(release):
    expected = create_manifest(release)

    assert verify_manifest(release, expected) == expected


@pytest.mark.parametrize(
    "operation",
    ["add", "remove", "modify", "version"],
)
def test_integrity_mismatch(release, operation):
    optional = release / "optional.py"
    optional.write_bytes(b"original")

    expected = create_manifest(release)

    if operation == "add":
        (release / "extra.py").write_bytes(b"extra")
    elif operation == "remove":
        optional.unlink()
    elif operation == "modify":
        optional.write_bytes(b"modified")
    else:
        (release / "VERSION").write_bytes(b"0.2.0")

    with pytest.raises(ManifestError):
        verify_manifest(release, expected)


def test_same_size_modified_file(release):
    path = release / "optional.py"
    path.write_bytes(b"AAAA")

    expected = create_manifest(release)
    path.write_bytes(b"BBBB")

    with pytest.raises(ManifestError):
        verify_manifest(release, expected)


def test_missing_required_file(release):
    (release / "VERSION").unlink()

    with pytest.raises(ManifestError):
        create_manifest(release)


def test_invalid_version(release):
    (release / "VERSION").write_bytes(b"invalid")

    with pytest.raises(ManifestError):
        create_manifest(release)


def test_symlink_file_rejected(release, tmp_path):
    target = tmp_path / "external"
    target.write_bytes(b"external")

    (release / "link.py").symlink_to(target)

    with pytest.raises(ManifestError):
        create_manifest(release)


def test_symlink_directory_rejected(release, tmp_path):
    target = tmp_path / "external"
    target.mkdir()

    (release / "link").symlink_to(target)

    with pytest.raises(ManifestError):
        create_manifest(release)


def test_hardlink_rejected(release):
    (release / "alias.py").hardlink_to(
        release / "app/main.py"
    )

    with pytest.raises(ManifestError):
        create_manifest(release)


@pytest.mark.parametrize(
    "name",
    [
        "../outside",
        "/absolute",
        ".venv/bin/python",
        ".env",
        "backups/archive",
        "app/CON",
        "app/file.",
        "app//file",
    ],
)
def test_unsafe_manifest_paths(release, name):
    manifest = create_manifest(release)

    invalid = replace(
        manifest,
        files=manifest.files + (
            FileRecord(name, 1, "a" * 64),
        ),
    )

    with pytest.raises(ManifestError):
        validate_manifest(invalid)


def test_duplicate_path(release):
    manifest = create_manifest(release)

    invalid = replace(
        manifest,
        files=manifest.files + (manifest.files[0],),
    )

    with pytest.raises(ManifestError):
        validate_manifest(invalid)


def test_case_collision(release):
    manifest = create_manifest(release)

    invalid = replace(
        manifest,
        files=manifest.files + (
            FileRecord("APP/extra.py", 1, "a" * 64),
        ),
    )

    with pytest.raises(ManifestError):
        validate_manifest(invalid)


def test_file_as_directory(release):
    manifest = create_manifest(release)

    invalid = replace(
        manifest,
        files=manifest.files + (
            FileRecord("VERSION/child", 1, "a" * 64),
        ),
    )

    with pytest.raises(ManifestError):
        validate_manifest(invalid)


@pytest.mark.parametrize(
    "size",
    [-1, True, "10", policy.MAX_FILE_BYTES + 1],
)
def test_invalid_size(release, size):
    manifest = create_manifest(release)

    invalid = replace(
        manifest,
        files=manifest.files + (
            FileRecord("extra.py", size, "a" * 64),
        ),
    )

    with pytest.raises(ManifestError):
        validate_manifest(invalid)


@pytest.mark.parametrize(
    "digest",
    ["", "z" * 64, "a" * 63, None],
)
def test_invalid_checksum(release, digest):
    manifest = create_manifest(release)

    invalid = replace(
        manifest,
        files=manifest.files + (
            FileRecord("extra.py", 1, digest),
        ),
    )

    with pytest.raises(ManifestError):
        validate_manifest(invalid)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"invalid",
        b"[]",
        b"null",
        b'{"schema":1,"schema":1}',
        b'{"schema":true,"version":"0.1.0","files":[]}',
    ],
)
def test_invalid_manifest_document(raw):
    with pytest.raises(ManifestError):
        parse_manifest(raw)


def test_unknown_schema(release):
    data = json.loads(
        manifest_bytes(create_manifest(release))
    )

    data["schema"] = 2

    with pytest.raises(ManifestError):
        parse_manifest(json.dumps(data).encode("ascii"))


def test_manifest_size_limit(release, monkeypatch):
    raw = manifest_bytes(create_manifest(release))

    monkeypatch.setattr(module, "MAX_MANIFEST_BYTES", 1)

    with pytest.raises(ManifestError):
        parse_manifest(raw)


def test_inventory_does_not_modify_release(release):
    before = {
        path.relative_to(release): path.read_bytes()
        for path in release.rglob("*")
        if path.is_file()
    }

    create_manifest(release)

    after = {
        path.relative_to(release): path.read_bytes()
        for path in release.rglob("*")
        if path.is_file()
    }

    assert before == after
