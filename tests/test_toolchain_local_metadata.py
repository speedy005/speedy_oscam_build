"""Offline tests for local toolchain metadata preparation."""

import os
import socket
import subprocess

import pytest

from app.services.toolchain_manager.local_metadata import (
    prepare_local_metadata,
)

from app.services.toolchain_manager.installation_metadata import (
    InstallationMetadataError,
    write_metadata,
    read_metadata,
)

from app.services.toolchain_manager.installed_versions import (
    inspect_installed_version,
    InstallationStatus,
)

from app.services.toolchain_manager.download_catalog import (
    ToolchainDownload,
)

from app.services.toolchain_manager.update_planner import (
    plan_update,
    UpdateStatus,
)


@pytest.fixture(autouse=True)
def block_external_access(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("External access forbidden.")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(os, "system", blocked)


@pytest.fixture
def staged():
    return {
        "transaction_staged": True,
        "archive_verified": True,
        "extraction_verified": True,
        "installed": False,
        "installation_authorized": False,
        "source": "local_archive",
        "toolchain_id": "test-toolchain",
        "filename": "test.tar.xz",
        "sha256": "a" * 64,
        "size_bytes": 1024,
    }


def test_metadata_creation(staged):
    result = prepare_local_metadata(
        staged, version="1.2.3"
    )

    assert result.schema_version == 1
    assert result.provider == "local_archive"
    assert result.toolchain_id == "test-toolchain"
    assert result.version == "1.2.3"
    assert result.sha256 == staged["sha256"]
    assert result.size_bytes == 1024


def test_existing_metadata_format(staged, tmp_path):
    result = prepare_local_metadata(
        staged, version="1.2.3"
    )

    target = tmp_path / result.toolchain_id
    target.mkdir()

    write_metadata(target, result)

    assert read_metadata(
        target, expected_id=result.toolchain_id
    ) == result

    installed = inspect_installed_version(
        tmp_path, result.toolchain_id
    )

    assert installed.status == InstallationStatus.INSTALLED
    assert installed.version == "1.2.3"


def test_no_download_required(staged, tmp_path):
    result = prepare_local_metadata(
        staged, version="1.2.3"
    )

    target = tmp_path / result.toolchain_id
    target.mkdir()

    write_metadata(target, result)

    installed = inspect_installed_version(
        tmp_path, result.toolchain_id
    )

    plan = plan_update(installed)

    assert plan.status == UpdateStatus.NO_DOWNLOAD
    assert plan.actionable is False


def test_provider_change_protected(staged, tmp_path):
    result = prepare_local_metadata(
        staged, version="1.2.3"
    )

    target = tmp_path / result.toolchain_id
    target.mkdir()

    write_metadata(target, result)

    installed = inspect_installed_version(
        tmp_path, result.toolchain_id
    )

    available = ToolchainDownload(
        toolchain_id=result.toolchain_id,
        version="2.0.0",
        provider="test-provider",
        url="https://example.invalid/test.tar.xz",
        filename="test.tar.xz",
        sha256="b" * 64,
        size_bytes=2048,
    )

    plan = plan_update(installed, available)

    assert plan.status == UpdateStatus.PROVIDER_CHANGED
    assert plan.actionable is False


@pytest.mark.parametrize("override", [
    {"transaction_staged": False},
    {"archive_verified": False},
    {"extraction_verified": False},
    {"installed": True},
    {"installation_authorized": True},
    {"source": "download"},
    {"toolchain_id": "native"},
    {"toolchain_id": "../unsafe"},
    {"sha256": "invalid"},
    {"size_bytes": 0},
    {"size_bytes": True},
    {"filename": "../test.tar.xz"},
    {"archive_verified": 1},
])
def test_invalid_staging_rejected(staged, override):
    with pytest.raises(InstallationMetadataError):
        prepare_local_metadata(
            {**staged, **override},
            version="1.2.3",
        )


@pytest.mark.parametrize("version", [
    None,
    "",
    "unknown",
    "../unsafe",
    True,
])
def test_invalid_version_rejected(staged, version):
    with pytest.raises(InstallationMetadataError):
        prepare_local_metadata(
            staged, version=version
        )


def test_no_staging_mutation(staged):
    original = dict(staged)

    prepare_local_metadata(
        staged, version="1.2.3"
    )

    assert staged == original
