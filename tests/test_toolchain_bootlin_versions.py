"""Offline Bootlin package version tests."""

import pytest

from app.services.toolchain_manager.versions import (
    VersionRelation,
    parse_version,
    parse_bootlin_version,
    compare_provider_versions,
)


@pytest.mark.parametrize("value,expected", [
    ("2018.11-1", (2018, 11, 1)),
    ("2024.05-1", (2024, 5, 1)),
    ("2024.05-10", (2024, 5, 10)),
    ("2025.01-2", (2025, 1, 2)),
])
def test_valid_bootlin_version(value, expected):
    assert parse_bootlin_version(value) == expected


@pytest.mark.parametrize("value", [
    None,
    True,
    123,
    "",
    "2018.11",
    "2018.11.1",
    "2018.11-0",
    "2018.00-1",
    "2018.13-1",
    "2018.1-1",
    "2018.11-rc1",
    "2018.11-beta",
    "2018.11-1+custom",
    "2018.11-1 ",
    " 2018.11-1",
    "v2018.11-1",
    "2018.11-1234567890",
    "../2018.11-1",
    "1999.11-1",
])
def test_invalid_bootlin_version(value):
    assert parse_bootlin_version(value) is None


@pytest.mark.parametrize("current,candidate,expected", [
    ("2018.11-1", "2018.11-2", VersionRelation.OLDER),
    ("2018.11-2", "2018.11-10", VersionRelation.OLDER),
    ("2018.11-10", "2018.11-2", VersionRelation.NEWER),
    ("2018.11-1", "2018.11-1", VersionRelation.EQUAL),
    ("2018.11-1", "2024.05-1", VersionRelation.OLDER),
    ("2024.05-1", "2018.11-1", VersionRelation.NEWER),
    ("2024.09-1", "2024.11-1", VersionRelation.OLDER),
    ("2024.12-9", "2025.01-1", VersionRelation.OLDER),
    ("2018.11.1", "2018.11-1", VersionRelation.UNKNOWN),
    ("2018.11-1", "2018.11-rc1", VersionRelation.UNKNOWN),
])
def test_bootlin_comparison(current, candidate, expected):
    assert compare_provider_versions(
        current, candidate, "bootlin"
    ) == expected


@pytest.mark.parametrize("provider", [
    "speedy005",
    "local_archive",
    "unknown",
])
def test_bootlin_format_not_enabled_for_other_providers(provider):
    assert compare_provider_versions(
        "2018.11-1", "2024.05-1", provider
    ) == VersionRelation.UNKNOWN


def test_existing_numeric_format_preserved():
    assert compare_provider_versions(
        "1.9", "1.10", "speedy005"
    ) == VersionRelation.OLDER


def test_general_parser_unchanged():
    assert parse_version("2018.11-1") is None
    assert parse_version("2018.11.1") == (2018, 11, 1)


def test_bootlin_planner_integration(tmp_path):
    from app.services.toolchain_manager.download_catalog import (
        ToolchainDownload,
    )
    from app.services.toolchain_manager.installation_metadata import (
        create_metadata,
        write_metadata,
    )
    from app.services.toolchain_manager.installed_versions import (
        inspect_installed_version,
    )
    from app.services.toolchain_manager.update_planner import (
        plan_update,
        UpdateStatus,
    )
    from dataclasses import replace

    entry = ToolchainDownload(
        toolchain_id="aarch64_generic",
        version="2018.11-1",
        provider="bootlin",
        url="https://toolchains.bootlin.com/simulation.tar.xz",
        filename="simulation.tar.xz",
        sha256="a" * 64,
        size_bytes=100,
    )

    root = tmp_path / "toolchains"
    root.mkdir()

    target = root / entry.toolchain_id
    target.mkdir()

    write_metadata(target, create_metadata(entry))

    installed = inspect_installed_version(
        root, entry.toolchain_id
    )

    assert plan_update(
        installed, entry
    ).status == UpdateStatus.UP_TO_DATE

    newer = replace(
        entry,
        version="2018.11-2",
        sha256="b" * 64,
    )

    plan = plan_update(installed, newer)

    assert plan.status == UpdateStatus.UPDATE_AVAILABLE
    assert plan.actionable is True

    older = replace(entry, version="2018.10-1")

    assert plan_update(
        installed, older
    ).status == UpdateStatus.NEWER_INSTALLED

    changed_provider = replace(
        newer, provider="speedy005"
    )

    plan = plan_update(installed, changed_provider)

    assert plan.status == UpdateStatus.PROVIDER_CHANGED
    assert plan.actionable is False

    unknown = replace(entry, version="2018.11-rc1")

    plan = plan_update(installed, unknown)

    assert plan.status == UpdateStatus.UNKNOWN_VERSION
    assert plan.actionable is False

    changed_package = replace(
        entry, sha256="c" * 64
    )

    plan = plan_update(installed, changed_package)

    assert plan.status == UpdateStatus.PACKAGE_CHANGED
    assert plan.actionable is False
