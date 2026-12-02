"""Installed file integrity regression."""

from dataclasses import replace
import hashlib
import os

import pytest

from installer.installed_file_integrity import (
    ExpectedInstalledFile,
    InstalledFileError,
    verify_installed_files,
)


@pytest.fixture
def installed(tmp_path):
    root = tmp_path / "site-packages"
    root.mkdir()

    package = root / "fixture"
    package.mkdir()

    content = b"raise RuntimeError('Must not execute')\n"

    path = package / "__init__.py"
    path.write_bytes(content)

    record = ExpectedInstalledFile(
        relative_path="fixture/__init__.py",
        size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )

    return root, path, record


def test_verified_file(installed):
    root, path, record = installed

    result = verify_installed_files(
        root, (record,)
    )

    assert result.verified_files == 1
    assert result.verified_bytes == record.size
    assert result.expected_files_verified
    assert not result.complete_inventory_verified
    assert not result.generated_scripts_verified
    assert not result.release_authentication_verified
    assert not result.installation_complete
    assert not result.startup_authorized
    assert not result.production_authorized


def test_multiple_files(installed):
    root, path, record = installed

    second = root / "empty.txt"
    second.write_bytes(b"")

    empty = ExpectedInstalledFile(
        relative_path="empty.txt",
        size=0,
        sha256=hashlib.sha256(b"").hexdigest(),
    )

    result = verify_installed_files(
        root, (record, empty)
    )

    assert result.verified_files == 2
    assert result.verified_bytes == record.size


def test_modified_same_size(installed):
    root, path, record = installed

    path.write_bytes(b"x" * record.size)

    with pytest.raises(
        InstalledFileError,
        match="SHA256 mismatch",
    ):
        verify_installed_files(root, (record,))


def test_modified_size(installed):
    root, path, record = installed
    path.write_bytes(b"changed")

    with pytest.raises(InstalledFileError):
        verify_installed_files(root, (record,))


def test_missing_file(installed):
    root, path, record = installed
    path.unlink()

    with pytest.raises(InstalledFileError):
        verify_installed_files(root, (record,))


def test_file_symlink(installed, tmp_path):
    root, path, record = installed

    external = tmp_path / "external.py"
    path.rename(external)
    path.symlink_to(external)

    with pytest.raises(InstalledFileError):
        verify_installed_files(root, (record,))


def test_parent_symlink(installed, tmp_path):
    root, path, record = installed

    external = tmp_path / "external"
    path.parent.rename(external)
    path.parent.symlink_to(
        external, target_is_directory=True
    )

    with pytest.raises(InstalledFileError):
        verify_installed_files(root, (record,))


def test_hardlink(installed, tmp_path):
    root, path, record = installed

    os.link(path, tmp_path / "hardlink")

    with pytest.raises(InstalledFileError):
        verify_installed_files(root, (record,))


def test_duplicate_record(installed):
    root, path, record = installed

    with pytest.raises(InstalledFileError):
        verify_installed_files(
            root, (record, record)
        )


@pytest.mark.parametrize(
    "name",
    [
        "",
        "/etc/passwd",
        "../external",
        "fixture/../external",
        "fixture//file",
        "fixture/./file",
        "fixture\\file",
        "fixture/\x00file",
        "fixture/file\n",
    ],
)
def test_unsafe_relative_path(installed, name):
    root, path, record = installed

    with pytest.raises(InstalledFileError):
        verify_installed_files(
            root,
            (replace(record, relative_path=name),),
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("size", -1),
        ("size", True),
        ("size", 1024 * 1024 * 1024),
        ("sha256", ""),
        ("sha256", "z" * 64),
        ("sha256", "0" * 63),
    ],
)
def test_invalid_record(installed, field, value):
    root, path, record = installed

    with pytest.raises(InstalledFileError):
        verify_installed_files(
            root,
            (replace(record, **{field: value}),),
        )


def test_empty_inventory(installed):
    root, path, record = installed

    with pytest.raises(InstalledFileError):
        verify_installed_files(root, ())


def test_extra_file_does_not_claim_complete_inventory(
    installed,
):
    root, path, record = installed

    (root / "unexpected.py").write_bytes(b"unexpected")

    result = verify_installed_files(root, (record,))

    assert result.expected_files_verified
    assert not result.complete_inventory_verified
    assert not result.startup_authorized


@pytest.mark.parametrize(
    "root_name",
    ["site-packages", "environment", "invalid"],
)
def test_wheel_binding_invalid_root(
    tmp_path, root_name
):
    from installer.installed_file_integrity import (
        expected_files_from_wheel,
    )

    with pytest.raises(
        InstalledFileError,
        match="Invalid environment root",
    ):
        expected_files_from_wheel(
            tmp_path / root_name,
            None,
            None,
            None,
        )


def test_wheel_binding_requires_verified_wheel(
    tmp_path,
):
    from installer.installed_file_integrity import (
        expected_files_from_wheel,
    )

    with pytest.raises(
        InstalledFileError,
        match="Verified wheel required",
    ):
        expected_files_from_wheel(
            tmp_path / ".venv",
            None,
            None,
            None,
        )
