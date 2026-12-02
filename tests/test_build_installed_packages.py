"""Installed package inventory regression."""

import pytest

from installer.installed_packages import (
    InstalledPackageError,
    compare_installed_packages,
    require_matching_packages,
)


EXPECTED = (
    ("pip", "25.0"),
    ("fastapi", "0.115.0"),
    ("uvicorn", "0.34.0"),
)


def test_matching_inventory():
    result = require_matching_packages(
        EXPECTED,
        EXPECTED,
    )

    assert result.inventory_matches
    assert result.missing == ()
    assert result.unexpected == ()
    assert result.mismatched == ()

    assert not result.execution_verified
    assert not result.files_verified
    assert not result.installation_complete
    assert not result.startup_authorized
    assert not result.production_authorized


def test_order_independent():
    result = require_matching_packages(
        EXPECTED,
        tuple(reversed(EXPECTED)),
    )

    assert result.inventory_matches


def test_normalized_names():
    result = require_matching_packages(
        (("pip", "25.0"), ("Test_Package", "1.0")),
        (("PIP", "25.0"), ("test-package", "1.0")),
    )

    assert result.inventory_matches


def test_equivalent_versions():
    result = require_matching_packages(
        (("pip", "25.0"),),
        (("pip", "25.0.0"),),
    )

    assert result.inventory_matches


def test_missing_package():
    result = compare_installed_packages(
        EXPECTED,
        EXPECTED[:-1],
    )

    assert result.missing == ("uvicorn",)
    assert not result.inventory_matches


def test_unexpected_package():
    result = compare_installed_packages(
        EXPECTED,
        EXPECTED + (("extra", "1.0"),),
    )

    assert result.unexpected == ("extra",)
    assert not result.inventory_matches


def test_wrong_version():
    result = compare_installed_packages(
        EXPECTED,
        (
            ("pip", "25.0"),
            ("fastapi", "0.115.0"),
            ("uvicorn", "0.33.0"),
        ),
    )

    assert result.mismatched == (
        ("uvicorn", "0.34.0", "0.33.0"),
    )

    assert not result.inventory_matches


def test_combined_mismatch():
    result = compare_installed_packages(
        EXPECTED,
        (("pip", "24.0"), ("extra", "1.0")),
    )

    assert result.missing == ("fastapi", "uvicorn")
    assert result.unexpected == ("extra",)
    assert result.mismatched == (
        ("pip", "25.0", "24.0"),
    )

    assert not result.inventory_matches


@pytest.mark.parametrize(
    "reported",
    [
        (),
        EXPECTED[:-1],
        EXPECTED + (("extra", "1.0"),),
        (("pip", "24.0"),),
    ],
)
def test_strict_mismatch_rejected(reported):
    with pytest.raises(InstalledPackageError):
        require_matching_packages(
            EXPECTED,
            reported,
        )


@pytest.mark.parametrize(
    "reported",
    [
        None,
        {},
        ("pip",),
        (("pip",),),
        (("pip", "25.0", "extra"),),
        (("", "1.0"),),
        (("../pip", "1.0"),),
        (("pip", "invalid"),),
        (("pip", ""),),
        (("pip", None),),
        (("pip", " 25.0"),),
        (("pip", "25.0"), ("PIP", "25.0")),
        (("test_package", "1"), ("test-package", "1")),
    ],
)
def test_invalid_inventory(reported):
    with pytest.raises(InstalledPackageError):
        compare_installed_packages(
            EXPECTED,
            reported,
        )


@pytest.mark.parametrize(
    "expected",
    [
        (),
        (("fastapi", "0.115.0"),),
        (("pip", "25.0"), ("pip", "25.0")),
    ],
)
def test_invalid_expected_inventory(expected):
    with pytest.raises(InstalledPackageError):
        compare_installed_packages(
            expected,
            EXPECTED,
        )


def test_inventory_limit():
    with pytest.raises(
        InstalledPackageError,
        match="limit exceeded",
    ):
        compare_installed_packages(
            EXPECTED,
            [("pip", "25.0")] * 10001,
        )


@pytest.fixture
def package_directory(tmp_path):
    root = tmp_path / "site-packages"
    root.mkdir()
    return root


def write_package(root, name, version, content=None):
    directory = root / f"{name}-{version}.dist-info"
    directory.mkdir()

    metadata = directory / "METADATA"

    if content is None:
        content = (
            "Metadata-Version: 2.1\n"
            f"Name: {name}\n"
            f"Version: {version}\n\n"
        )

    metadata.write_text(content, encoding="utf-8")

    return metadata


def test_read_installed_inventory(package_directory):
    from installer.installed_packages import (
        read_installed_inventory,
    )

    for name, version in EXPECTED:
        write_package(package_directory, name, version)

    assert read_installed_inventory(
        package_directory
    ) == tuple(sorted(EXPECTED))


def test_verify_installed_inventory(package_directory):
    from installer.installed_packages import (
        verify_installed_inventory,
    )

    for name, version in EXPECTED:
        write_package(package_directory, name, version)

    result = verify_installed_inventory(
        EXPECTED,
        package_directory,
    )

    assert result.inventory_matches
    assert not result.files_verified
    assert not result.startup_authorized


def test_empty_installed_inventory(package_directory):
    from installer.installed_packages import (
        read_installed_inventory,
    )

    assert read_installed_inventory(
        package_directory
    ) == ()


def test_missing_installed_package(package_directory):
    from installer.installed_packages import (
        verify_installed_inventory,
    )

    write_package(package_directory, "pip", "25.0")

    with pytest.raises(InstalledPackageError):
        verify_installed_inventory(
            EXPECTED,
            package_directory,
        )


def test_duplicate_installed_package(package_directory):
    from installer.installed_packages import (
        read_installed_inventory,
    )

    write_package(package_directory, "pip", "25.0")
    write_package(package_directory, "PIP", "24.0")

    with pytest.raises(InstalledPackageError):
        read_installed_inventory(package_directory)


@pytest.mark.parametrize(
    "content",
    [
        "Name: pip\n",
        "Version: 25.0\n",
        "Name: pip\nName: other\nVersion: 25.0\n",
        "Name: pip\nVersion: 25.0\nVersion: 24.0\n",
        "Name: pip\nVersion: invalid\n",
        "Name: ../pip\nVersion: 25.0\n",
        "",
    ],
)
def test_invalid_installed_metadata(
    package_directory, content
):
    from installer.installed_packages import (
        read_installed_inventory,
    )

    write_package(
        package_directory,
        "pip",
        "25.0",
        content,
    )

    with pytest.raises(InstalledPackageError):
        read_installed_inventory(package_directory)


def test_metadata_symlink(package_directory, tmp_path):
    from installer.installed_packages import (
        read_installed_inventory,
    )

    metadata = write_package(
        package_directory,
        "pip",
        "25.0",
    )

    external = tmp_path / "external-metadata"
    metadata.rename(external)
    metadata.symlink_to(external)

    with pytest.raises(InstalledPackageError):
        read_installed_inventory(package_directory)


def test_distribution_symlink(package_directory, tmp_path):
    from installer.installed_packages import (
        read_installed_inventory,
    )

    external = tmp_path / "external.dist-info"
    external.mkdir()

    target = package_directory / "pip-25.0.dist-info"
    target.symlink_to(external, target_is_directory=True)

    with pytest.raises(InstalledPackageError):
        read_installed_inventory(package_directory)


def test_missing_metadata(package_directory):
    from installer.installed_packages import (
        read_installed_inventory,
    )

    (package_directory / "pip-25.0.dist-info").mkdir()

    with pytest.raises(InstalledPackageError):
        read_installed_inventory(package_directory)


def test_legacy_metadata_rejected(package_directory):
    from installer.installed_packages import (
        read_installed_inventory,
    )

    (package_directory / "pip.egg-info").mkdir()

    with pytest.raises(InstalledPackageError):
        read_installed_inventory(package_directory)


def test_oversized_metadata(package_directory):
    from installer.installed_packages import (
        MAX_METADATA_BYTES,
        read_installed_inventory,
    )

    metadata = write_package(
        package_directory,
        "pip",
        "25.0",
    )

    with metadata.open("wb") as stream:
        stream.truncate(MAX_METADATA_BYTES + 1)

    with pytest.raises(InstalledPackageError):
        read_installed_inventory(package_directory)


def test_packages_are_not_imported(package_directory):
    from installer.installed_packages import (
        read_installed_inventory,
    )

    write_package(package_directory, "pip", "25.0")

    (package_directory / "pip.py").write_text(
        "raise RuntimeError('Unexpected import')",
        encoding="utf-8",
    )

    assert read_installed_inventory(
        package_directory
    ) == (("pip", "25.0"),)
