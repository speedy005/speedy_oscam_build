import os
import socket
import subprocess

import pytest

from app.services.toolchain_manager.download_catalog import (
    ToolchainDownload,
)

from app.services.toolchain_manager.installation_metadata import (
    METADATA_FILENAME,
    create_metadata,
    write_metadata,
)

from app.services.toolchain_manager.installed_versions import (
    InstallationStatus,
    inspect_installed_version,
    inspect_installed_versions,
)


ENTRY = ToolchainDownload(
    toolchain_id="test_toolchain",
    version="1.2.3",
    provider="speedy005",
    url="https://github.com/test/archive.tar.xz",
    filename="archive.tar.xz",
    sha256="a" * 64,
    size_bytes=123,
)


@pytest.fixture(autouse=True)
def block_external_operations(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("External operation forbidden.")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)


def test_installed(tmp_path):
    target = tmp_path / ENTRY.toolchain_id
    target.mkdir()

    metadata = create_metadata(ENTRY)
    write_metadata(target, metadata)

    result = inspect_installed_version(
        tmp_path, ENTRY.toolchain_id
    )

    assert result.status == InstallationStatus.INSTALLED
    assert result.version == ENTRY.version
    assert result.metadata == metadata


def test_not_installed(tmp_path):
    result = inspect_installed_version(tmp_path, "missing")

    assert result.status == InstallationStatus.NOT_INSTALLED
    assert result.version is None


def test_missing_root(tmp_path):
    result = inspect_installed_version(
        tmp_path / "missing", "test"
    )

    assert result.status == InstallationStatus.NOT_INSTALLED
    assert not (tmp_path / "missing").exists()


def test_unknown_version(tmp_path):
    target = tmp_path / "legacy"
    target.mkdir()

    (target / "compiler").write_text("existing compiler")

    result = inspect_installed_version(tmp_path, "legacy")

    assert result.status == InstallationStatus.UNKNOWN_VERSION
    assert result.version is None
    assert not (target / METADATA_FILENAME).exists()


def test_invalid_metadata(tmp_path):
    target = tmp_path / "broken"
    target.mkdir()

    (target / METADATA_FILENAME).write_text("invalid")

    result = inspect_installed_version(tmp_path, "broken")

    assert result.status == InstallationStatus.INVALID_METADATA
    assert result.version is None


def test_wrong_metadata_id(tmp_path):
    target = tmp_path / "other"
    target.mkdir()

    write_metadata(target, create_metadata(ENTRY))

    result = inspect_installed_version(tmp_path, "other")

    assert result.status == InstallationStatus.INVALID_METADATA


def test_symlink_installation(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()

    (tmp_path / "test").symlink_to(
        outside, target_is_directory=True
    )

    result = inspect_installed_version(tmp_path, "test")

    assert result.status == InstallationStatus.UNSAFE_PATH


def test_symlink_root(tmp_path):
    real = tmp_path / "real"
    real.mkdir()

    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)

    result = inspect_installed_version(link, "test")

    assert result.status == InstallationStatus.UNSAFE_PATH


def test_regular_file_instead_of_directory(tmp_path):
    (tmp_path / "test").write_text("not a directory")

    result = inspect_installed_version(tmp_path, "test")

    assert result.status == InstallationStatus.UNSAFE_PATH


def test_symlink_metadata(tmp_path):
    target = tmp_path / "test"
    target.mkdir()

    outside = tmp_path / "outside"
    outside.write_text("unchanged")

    (target / METADATA_FILENAME).symlink_to(outside)

    result = inspect_installed_version(tmp_path, "test")

    assert result.status == InstallationStatus.INVALID_METADATA
    assert outside.read_text() == "unchanged"


@pytest.mark.parametrize("toolchain_id", [
    None,
    True,
    123,
    "",
    ".",
    "..",
    "../outside",
    "/tmp/test",
    "a/b",
    "a..b",
    "a\\b",
    "a\nb",
    "a" * 129,
])
def test_invalid_id(tmp_path, toolchain_id):
    with pytest.raises(ValueError):
        inspect_installed_version(tmp_path, toolchain_id)


def test_multiple_toolchains(tmp_path):
    (tmp_path / "legacy").mkdir()

    results = inspect_installed_versions(
        tmp_path, ["missing", "legacy"]
    )

    assert [item.toolchain_id for item in results] == [
        "legacy", "missing"
    ]

    assert results[0].status == InstallationStatus.UNKNOWN_VERSION
    assert results[1].status == InstallationStatus.NOT_INSTALLED


@pytest.mark.parametrize("ids", [
    ["test", "test"],
    ["test", "TEST"],
    ["test", None],
])
def test_invalid_batch(tmp_path, ids):
    with pytest.raises(ValueError):
        inspect_installed_versions(tmp_path, ids)


def test_empty_batch(tmp_path):
    assert inspect_installed_versions(tmp_path, []) == ()
