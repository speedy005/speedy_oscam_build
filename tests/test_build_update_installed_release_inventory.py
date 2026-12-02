"""Installed program inventory regression."""

import hashlib
import os

import pytest

from installer.release_archive import REQUIRED_FILES

from installer.release_manifest import (
    create_manifest,
    manifest_bytes,
)

from updater.release_identity import ReleaseIdentity

from updater.installed_release_inventory import (
    inspect_installed_inventory,
)


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / "speedy_oscam_build"
    root.mkdir(mode=0o700)

    paths = set(REQUIRED_FILES)
    paths.add("app/inventory_fixture.py")

    for relative in sorted(paths):
        path = root / relative

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        path.write_bytes(
            b"1.0.0\n"
            if relative == "VERSION"
            else relative.encode("utf-8")
        )

    document = manifest_bytes(
        create_manifest(root)
    )

    identity = ReleaseIdentity(
        version="1.0.0",
        tag="v1.0.0",
        commit_sha="a" * 40,
        manifest_sha256=hashlib.sha256(
            document
        ).hexdigest(),
    )

    return root, identity, document


def inspect(installation):
    result = inspect_installed_inventory(
        *installation
    )

    for field in (
        "complete_inventory_verified",
        "environment_verified",
        "cache_contents_verified",
        "release_authentication_verified",
        "network_performed",
        "download_performed",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ):
        assert getattr(result, field) is False

    return result


def test_clean_inventory(installation):
    result = inspect(installation)

    assert result.status == "verification_required"
    assert result.reason == "program_inventory_verified"
    assert result.program_inventory_verified is True
    assert result.expected_files_verified is True
    assert result.installed_version_verified is True

    assert not result.unexpected_files
    assert not result.unexpected_directories
    assert not result.unsafe_entries
    assert not result.missing_files


@pytest.mark.parametrize(
    "relative",
    [
        "app/unexpected.py",
        "app/unexpected.pyc",
        "app/unexpected.so",
        "app/INVENTORY_FIXTURE.py",
        "unexpected.txt",
        "sitecustomize.py",
        "usercustomize.py",
        "app/core/unexpected.json",
    ],
)
def test_unexpected_file(installation, relative):
    root, _, _ = installation

    path = root / relative
    path.write_bytes(b"preserve")

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == "unexpected_program_entries"
    assert result.unexpected_files == (relative,)
    assert result.program_inventory_verified is False
    assert path.read_bytes() == b"preserve"


@pytest.mark.parametrize(
    "relative",
    [
        "app/unexpected",
        "unknown-directory",
        ".git",
        "legacy_archive",
        "data",
    ],
)
def test_unexpected_directory(
    installation, relative
):
    root, _, _ = installation

    path = root / relative
    path.mkdir()

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.unexpected_directories == (relative,)
    assert path.is_dir()


@pytest.mark.parametrize(
    "relative",
    [".venv", "backups"],
)
def test_separate_root(installation, relative):
    root, _, _ = installation

    path = root / relative
    path.mkdir()

    fixture = path / "preserve.txt"
    fixture.write_bytes(b"preserve")

    result = inspect(installation)

    assert result.program_inventory_verified is True
    assert result.excluded_roots == (relative,)
    assert result.complete_inventory_verified is False
    assert fixture.read_bytes() == b"preserve"


@pytest.mark.parametrize(
    "relative",
    [".venv", "backups"],
)
def test_separate_root_symlink(
    installation, tmp_path, relative
):
    root, _, _ = installation

    external = tmp_path / "external"
    external.mkdir()

    (root / relative).symlink_to(
        external,
        target_is_directory=True,
    )

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.unsafe_entries == (relative,)


@pytest.mark.parametrize(
    "relative",
    [".venv", "backups"],
)
def test_separate_root_file(
    installation, relative
):
    root, _, _ = installation

    (root / relative).write_bytes(b"invalid")

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.unsafe_entries == (relative,)


@pytest.mark.parametrize(
    "name",
    [
        "inventory_fixture.cpython-314.pyc",
        "inventory_fixture.cpython-314.opt-1.pyc",
        "inventory_fixture.cpython-314.opt-2.pyc",
    ],
)
def test_cache_requires_verification(
    installation, name
):
    root, _, _ = installation

    cache = root / "app/__pycache__"
    cache.mkdir()

    path = cache / name
    path.write_bytes(b"unverified cache")

    result = inspect(installation)

    assert result.status == "verification_required"
    assert result.reason == (
        "python_cache_verification_required"
    )
    assert result.cache_files == (
        "app/__pycache__/" + name,
    )
    assert result.program_inventory_verified is False
    assert path.read_bytes() == b"unverified cache"


@pytest.mark.parametrize(
    "name",
    [
        "unknown.cpython-314.pyc",
        "inventory_fixture.pyc",
        "unexpected.py",
        "unexpected.txt",
    ],
)
def test_unexpected_cache_file(
    installation, name
):
    root, _, _ = installation

    cache = root / "app/__pycache__"
    cache.mkdir()

    (cache / name).write_bytes(b"preserve")

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.unexpected_files == (
        "app/__pycache__/" + name,
    )


def test_empty_cache_directory(installation):
    root, _, _ = installation

    (root / "app/__pycache__").mkdir()

    result = inspect(installation)

    assert result.program_inventory_verified is True
    assert not result.cache_files


def test_cache_symlink(installation, tmp_path):
    root, _, _ = installation

    external = tmp_path / "external-cache"
    external.mkdir()

    (root / "app/__pycache__").symlink_to(
        external,
        target_is_directory=True,
    )

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.unsafe_entries == (
        "app/__pycache__",
    )


def test_unexpected_hardlink(
    installation, tmp_path
):
    root, _, _ = installation

    external = tmp_path / "external"
    external.write_bytes(b"preserve")

    os.link(
        external,
        root / "unexpected.py",
    )

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.unsafe_entries == (
        "unexpected.py",
    )


def test_unexpected_fifo(installation):
    root, _, _ = installation

    os.mkfifo(root / "unexpected")

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.unsafe_entries == (
        "unexpected",
    )


def test_missing_expected_file(installation):
    root, _, _ = installation

    (root / "app/inventory_fixture.py").unlink()

    result = inspect(installation)

    assert result.status == "repair_required"
    assert result.missing_files == (
        "app/inventory_fixture.py",
    )


def test_modified_expected_file(installation):
    root, _, _ = installation

    (root / "app/inventory_fixture.py").write_bytes(
        b"modified"
    )

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == (
        "release_integrity_not_verified"
    )


def test_inventory_limit(
    installation, monkeypatch
):
    from updater import installed_release_inventory

    monkeypatch.setattr(
        installed_release_inventory,
        "MAX_MEMBERS",
        1,
    )

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == (
        "inventory_inspection_failed"
    )


def test_inventory_changed_during_inspection(
    installation, monkeypatch
):
    from updater import installed_release_inventory

    root, _, _ = installation

    original = (
        installed_release_inventory
        .inspect_installed_release
    )

    def verify(*args, **kwargs):
        result = original(*args, **kwargs)

        (root / "app/unexpected.py").write_bytes(
            b"preserve"
        )

        return result

    monkeypatch.setattr(
        installed_release_inventory,
        "inspect_installed_release",
        verify,
    )

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == "program_inventory_changed"
    assert result.unexpected_files == (
        "app/unexpected.py",
    )


def test_read_only_inventory(installation):
    root, _, _ = installation

    (root / "backups").mkdir()
    (root / "backups/preserve.txt").write_bytes(
        b"preserve"
    )

    def snapshot():
        return {
            path.relative_to(root).as_posix(): (
                path.read_bytes(),
                path.stat().st_mode,
                path.stat().st_mtime_ns,
            )
            for path in root.rglob("*")
            if path.is_file()
        }

    before = snapshot()

    inspect(installation)

    assert snapshot() == before
