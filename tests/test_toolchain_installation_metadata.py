import hashlib
import json
import os

from dataclasses import asdict, replace

import pytest

from app.services.toolchain_manager.download_catalog import (
    ToolchainDownload,
)

from app.services.toolchain_manager.installation_metadata import (
    METADATA_FILENAME,
    MAX_METADATA_BYTES,
    InstallationMetadataError,
    create_metadata,
    validate_metadata,
    write_metadata,
    read_metadata,
)


ENTRY = ToolchainDownload(
    toolchain_id="test_toolchain",
    version="1.2.3",
    provider="speedy005",
    url="https://github.com/test/archive.tar.xz",
    filename="archive.tar.xz",
    sha256=hashlib.sha256(b"test").hexdigest(),
    size_bytes=4,
)


def test_create_metadata():
    result = create_metadata(ENTRY)

    assert result.schema_version == 1
    assert result.toolchain_id == ENTRY.toolchain_id
    assert result.version == ENTRY.version
    assert result.provider == ENTRY.provider
    assert result.filename == ENTRY.filename
    assert result.sha256 == ENTRY.sha256
    assert result.size_bytes == ENTRY.size_bytes
    assert result.installed_at.endswith("+00:00")


def test_roundtrip(tmp_path):
    metadata = create_metadata(ENTRY)

    write_metadata(tmp_path, metadata)

    assert read_metadata(
        tmp_path, expected_id=ENTRY.toolchain_id
    ) == metadata


def test_missing_metadata(tmp_path):
    assert read_metadata(tmp_path) is None


def test_no_overwrite(tmp_path):
    original = create_metadata(ENTRY)

    write_metadata(tmp_path, original)

    with pytest.raises(FileExistsError):
        write_metadata(
            tmp_path, replace(original, version="2.0")
        )

    assert read_metadata(tmp_path) == original


def test_wrong_toolchain_id(tmp_path):
    write_metadata(tmp_path, create_metadata(ENTRY))

    with pytest.raises(InstallationMetadataError):
        read_metadata(tmp_path, expected_id="other")


@pytest.mark.parametrize("field,value", [
    ("schema_version", True),
    ("schema_version", 2),
    ("toolchain_id", "../test"),
    ("toolchain_id", "a..b"),
    ("toolchain_id", ""),
    ("version", ""),
    ("version", "1\n2"),
    ("version", None),
    ("provider", "../test"),
    ("filename", "../archive.tar.xz"),
    ("filename", "archive.exe"),
    ("sha256", "invalid"),
    ("sha256", "g" * 64),
    ("size_bytes", True),
    ("size_bytes", 0),
    ("size_bytes", -1),
    ("size_bytes", 9 * 1024**3),
    ("installed_at", "invalid"),
    ("installed_at", "2026-11-24T12:00:00"),
])
def test_invalid_fields(field, value):
    data = asdict(create_metadata(ENTRY))
    data[field] = value

    with pytest.raises(InstallationMetadataError):
        validate_metadata(data)


def test_extra_field():
    data = asdict(create_metadata(ENTRY))
    data["unexpected"] = True

    with pytest.raises(InstallationMetadataError):
        validate_metadata(data)


def test_missing_field():
    data = asdict(create_metadata(ENTRY))
    del data["version"]

    with pytest.raises(InstallationMetadataError):
        validate_metadata(data)


@pytest.mark.parametrize("payload", [
    b"",
    b"not json",
    b"[]",
    b'{"version":"1","version":"2"}',
    b"\xff",
    b"x" * (MAX_METADATA_BYTES + 1),
])
def test_invalid_metadata_file(tmp_path, payload):
    (tmp_path / METADATA_FILENAME).write_bytes(payload)

    with pytest.raises(InstallationMetadataError):
        read_metadata(tmp_path)


def test_symlink_metadata(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("unchanged")

    (tmp_path / METADATA_FILENAME).symlink_to(outside)

    with pytest.raises(OSError):
        read_metadata(tmp_path)

    with pytest.raises(FileExistsError):
        write_metadata(tmp_path, create_metadata(ENTRY))

    assert outside.read_text() == "unchanged"


def test_hardlink_metadata(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("{}")

    os.link(outside, tmp_path / METADATA_FILENAME)

    with pytest.raises(InstallationMetadataError):
        read_metadata(tmp_path)


def test_symlink_directory(tmp_path):
    real = tmp_path / "real"
    real.mkdir()

    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)

    with pytest.raises(OSError):
        write_metadata(link, create_metadata(ENTRY))

    with pytest.raises(OSError):
        read_metadata(link)

    assert list(real.iterdir()) == []


def test_fifo_metadata(tmp_path):
    os.mkfifo(tmp_path / METADATA_FILENAME)

    with pytest.raises(InstallationMetadataError):
        read_metadata(tmp_path)


def test_invalid_catalog_entry():
    with pytest.raises(InstallationMetadataError):
        create_metadata({})
