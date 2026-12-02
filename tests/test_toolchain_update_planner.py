import os
import socket
import subprocess

from dataclasses import replace

import pytest

from app.services.toolchain_manager.download_catalog import (
    ToolchainDownload,
)
from app.services.toolchain_manager.installation_metadata import (
    create_metadata,
    write_metadata,
)
from app.services.toolchain_manager.installed_versions import (
    InstalledToolchain,
    InstallationStatus,
)
from app.services.toolchain_manager.update_planner import (
    UpdateStatus,
    plan_update,
    plan_updates,
    summarize_updates,
)


ENTRY = ToolchainDownload(
    toolchain_id="test_toolchain",
    version="2.0.0",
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


def installed(**changes):
    metadata = create_metadata(replace(ENTRY, **changes))

    return InstalledToolchain(
        ENTRY.toolchain_id,
        InstallationStatus.INSTALLED,
        metadata=metadata,
    )


@pytest.mark.parametrize("version,expected", [
    ("1.0", UpdateStatus.UPDATE_AVAILABLE),
    ("1.9", UpdateStatus.UPDATE_AVAILABLE),
    ("2.0", UpdateStatus.UP_TO_DATE),
    ("2.0.0", UpdateStatus.UP_TO_DATE),
    ("v2.0", UpdateStatus.UP_TO_DATE),
    ("2.0.1", UpdateStatus.NEWER_INSTALLED),
    ("3.0", UpdateStatus.NEWER_INSTALLED),
    ("2.0-rc1", UpdateStatus.UNKNOWN_VERSION),
    ("custom", UpdateStatus.UNKNOWN_VERSION),
])
def test_version_decision(version, expected):
    result = plan_update(
        installed(version=version), ENTRY
    )

    assert result.status == expected


@pytest.mark.parametrize("status,expected", [
    (
        InstallationStatus.NOT_INSTALLED,
        UpdateStatus.INSTALL_AVAILABLE,
    ),
    (
        InstallationStatus.UNKNOWN_VERSION,
        UpdateStatus.UNKNOWN_VERSION,
    ),
    (
        InstallationStatus.INVALID_METADATA,
        UpdateStatus.INVALID_METADATA,
    ),
    (
        InstallationStatus.UNSAFE_PATH,
        UpdateStatus.UNSAFE_PATH,
    ),
])
def test_installation_status(status, expected):
    record = InstalledToolchain(
        ENTRY.toolchain_id, status
    )

    assert plan_update(record, ENTRY).status == expected


@pytest.mark.parametrize("changes", [
    {"sha256": "b" * 64},
    {"size_bytes": 124},
    {"filename": "different.tar.xz"},
])
def test_changed_package(changes):
    result = plan_update(
        installed(**changes), ENTRY
    )

    assert result.status == UpdateStatus.PACKAGE_CHANGED
    assert not result.actionable


def test_changed_provider():
    result = plan_update(
        installed(provider="other"), ENTRY
    )

    assert result.status == UpdateStatus.PROVIDER_CHANGED
    assert not result.actionable


def test_no_download():
    result = plan_update(installed())

    assert result.status == UpdateStatus.NO_DOWNLOAD
    assert not result.actionable


@pytest.mark.parametrize("status,expected", [
    (
        InstallationStatus.UNSAFE_PATH,
        UpdateStatus.UNSAFE_PATH,
    ),
    (
        InstallationStatus.INVALID_METADATA,
        UpdateStatus.INVALID_METADATA,
    ),
])
def test_unsafe_status_without_download(status, expected):
    record = InstalledToolchain(
        ENTRY.toolchain_id, status
    )

    assert plan_update(record).status == expected


def test_wrong_id():
    with pytest.raises(ValueError):
        plan_update(
            installed(),
            replace(ENTRY, toolchain_id="other"),
        )


def test_invalid_download():
    with pytest.raises(ValueError):
        plan_update(installed(), {})


def test_invalid_installation():
    with pytest.raises(ValueError):
        plan_update({}, ENTRY)


def test_duplicate_catalog(tmp_path):
    with pytest.raises(ValueError):
        plan_updates(
            tmp_path,
            [ENTRY.toolchain_id],
            [ENTRY, ENTRY],
        )


def test_batch_preview(tmp_path):
    target = tmp_path / ENTRY.toolchain_id
    target.mkdir()

    write_metadata(
        target,
        create_metadata(replace(ENTRY, version="1.0")),
    )

    (tmp_path / "legacy").mkdir()

    second = replace(
        ENTRY,
        toolchain_id="missing",
        size_bytes=456,
    )

    plans = plan_updates(
        tmp_path,
        ["missing", "legacy", ENTRY.toolchain_id],
        [ENTRY, second],
    )

    summary = summarize_updates(plans)

    assert summary["total"] == 3
    assert summary["actionable"] == 2
    assert summary["download_bytes"] == 579
    assert summary["counts"]["update_available"] == 1
    assert summary["counts"]["install_available"] == 1
    assert summary["counts"]["no_download"] == 1

    assert not (tmp_path / "missing").exists()


def test_empty_preview(tmp_path):
    summary = summarize_updates(
        plan_updates(tmp_path, [], [])
    )

    assert summary["total"] == 0
    assert summary["actionable"] == 0
    assert summary["download_bytes"] == 0


def test_serialization():
    result = plan_update(
        installed(version="1.0"), ENTRY
    ).to_dict()

    assert result["status"] == "update_available"
    assert result["actionable"] is True
    assert result["installed_version"] == "1.0"
    assert result["available_version"] == "2.0.0"
    assert result["download_bytes"] == 123


@pytest.mark.parametrize("status", list(UpdateStatus))
def test_actionable_status(status):
    from app.services.toolchain_manager.update_planner import (
        UpdatePlan,
    )

    plan = UpdatePlan("test", status)

    assert plan.actionable == (
        status in {
            UpdateStatus.UPDATE_AVAILABLE,
            UpdateStatus.INSTALL_AVAILABLE,
        }
    )
