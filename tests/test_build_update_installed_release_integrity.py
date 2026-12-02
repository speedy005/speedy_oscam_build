"""Installed release integrity regression."""

from dataclasses import replace
import hashlib
import os

import pytest

from installer.release_archive import REQUIRED_FILES

from installer.release_manifest import (
    create_manifest,
    manifest_bytes,
)

from updater.release_identity import ReleaseIdentity

from updater.release_manifest_binding import (
    ReleaseManifestBindingError,
)

from updater.installed_release_integrity import (
    InstalledReleaseIntegrityError,
    inspect_installed_release,
)


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / "speedy_oscam_build"
    root.mkdir(mode=0o700)

    paths = set(REQUIRED_FILES)

    paths.add("app/update_integrity_fixture.py")

    for relative in sorted(paths):
        path = root / relative

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        content = (
            b"1.0.0\n"
            if relative == "VERSION"
            else relative.encode("utf-8")
        )

        path.write_bytes(content)

    manifest = create_manifest(root)
    document = manifest_bytes(manifest)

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
    result = inspect_installed_release(
        *installation
    )

    for field in (
        "complete_inventory_verified",
        "release_authentication_verified",
        "network_performed",
        "download_performed",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ):
        assert getattr(result, field) is False

    return result


def test_valid_installed_release(installation):
    root, identity, document = installation

    manifest = create_manifest(root)

    result = inspect(installation)

    assert result.status == "verification_required"
    assert result.reason == (
        "expected_release_files_verified"
    )

    assert result.identity == identity
    assert result.manifest_binding_verified is True
    assert result.expected_files_verified is True
    assert result.installed_version_verified is True

    assert result.verified_files == len(manifest.files)

    assert result.verified_bytes == sum(
        item.size for item in manifest.files
    )


@pytest.mark.parametrize(
    "damage",
    ["same_size", "larger", "empty"],
)
def test_modified_file(installation, damage):
    root, _, _ = installation

    path = root / "app/update_integrity_fixture.py"

    original = path.read_bytes()

    if damage == "same_size":
        changed = b"x" * len(original)

    elif damage == "larger":
        changed = original + b"changed"

    else:
        changed = b""

    path.write_bytes(changed)

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == (
        "installed_file_integrity_mismatch"
    )

    assert result.expected_files_verified is False
    assert path.read_bytes() == changed


@pytest.mark.parametrize(
    "relative",
    [
        "VERSION",
        "app/update_integrity_fixture.py",
    ],
)
def test_missing_file(installation, relative):
    root, _, _ = installation

    path = root / relative
    path.unlink()

    result = inspect(installation)

    assert result.status == "repair_required"
    assert result.reason == "missing_release_files"
    assert result.missing == (relative,)
    assert result.expected_files_verified is False
    assert not path.exists()


def test_missing_directory(installation):
    root, _, _ = installation

    directory = root / "app"
    directory.rename(root / "app-moved")

    result = inspect(installation)

    assert result.status == "repair_required"
    assert "app/update_integrity_fixture.py" in (
        result.missing
    )


def test_file_symlink(installation, tmp_path):
    root, _, _ = installation

    path = root / "app/update_integrity_fixture.py"

    external = tmp_path / "external.py"
    external.write_bytes(path.read_bytes())

    path.unlink()
    path.symlink_to(external)

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == "unsafe_installed_file"
    assert path.is_symlink()


def test_file_hardlink(installation, tmp_path):
    root, _, _ = installation

    path = root / "app/update_integrity_fixture.py"

    os.link(path, tmp_path / "external.py")

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == "unsafe_installed_file"


def test_directory_symlink(installation, tmp_path):
    root, _, _ = installation

    directory = root / "app"
    external = tmp_path / "external-app"

    directory.rename(external)

    directory.symlink_to(
        external,
        target_is_directory=True,
    )

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == "unsafe_installed_file"


def test_directory_instead_of_file(installation):
    root, _, _ = installation

    path = root / "app/update_integrity_fixture.py"

    path.unlink()
    path.mkdir()

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == "unsafe_installed_file"


def test_fifo_instead_of_file(installation):
    root, _, _ = installation

    path = root / "app/update_integrity_fixture.py"

    path.unlink()
    os.mkfifo(path)

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == "unsafe_installed_file"


def test_changed_version_file(installation):
    root, _, _ = installation

    path = root / "VERSION"
    path.write_bytes(b"9.0.0\n")

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.expected_files_verified is False


def test_manifest_version_content_mismatch(
    installation,
):
    from installer.release_manifest import (
        parse_manifest,
    )

    root, identity, document = installation

    manifest = parse_manifest(document)

    content = b"9.0.0\n"

    (root / "VERSION").write_bytes(content)

    records = tuple(
        replace(
            item,
            size=len(content),
            sha256=hashlib.sha256(
                content
            ).hexdigest(),
        )
        if item.path == "VERSION"
        else item
        for item in manifest.files
    )

    document = manifest_bytes(
        replace(manifest, files=records)
    )

    identity = replace(
        identity,
        manifest_sha256=hashlib.sha256(
            document
        ).hexdigest(),
    )

    result = inspect(
        (root, identity, document)
    )

    assert result.status == "blocked"
    assert result.reason == (
        "installed_version_mismatch"
    )


@pytest.mark.parametrize(
    "relative",
    [
        ".venv/pyvenv.cfg",
        ".venv/lib/fixture.py",
        "app/__pycache__/fixture.pyc",
        "backups/user-fixture.txt",
        "app/unexpected_fixture.py",
    ],
)
def test_extra_files_not_modified(
    installation, relative
):
    root, _, _ = installation

    path = root / relative

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    path.write_bytes(b"preserve this content")

    result = inspect(installation)

    assert result.expected_files_verified is True
    assert result.complete_inventory_verified is False
    assert path.read_bytes() == b"preserve this content"


@pytest.mark.parametrize(
    "kind",
    ["relative", "wrong_name", "symlink", "missing"],
)
def test_invalid_root(
    installation, tmp_path, kind
):
    root, identity, document = installation

    if kind == "relative":
        invalid = root.relative_to(tmp_path)

    elif kind == "wrong_name":
        invalid = tmp_path / "other"
        invalid.mkdir()

    elif kind == "symlink":
        parent = tmp_path / "alias-parent"
        parent.mkdir()

        invalid = parent / "speedy_oscam_build"

        invalid.symlink_to(
            root,
            target_is_directory=True,
        )

    else:
        invalid = (
            tmp_path
            / "missing"
            / "speedy_oscam_build"
        )

    with pytest.raises(
        InstalledReleaseIntegrityError
    ):
        inspect_installed_release(
            invalid,
            identity,
            document,
        )


def test_wrong_manifest_hash(installation):
    root, identity, document = installation

    with pytest.raises(
        ReleaseManifestBindingError
    ):
        inspect_installed_release(
            root,
            replace(
                identity,
                manifest_sha256="f" * 64,
            ),
            document,
        )


def test_changed_file_during_inspection(
    installation, monkeypatch
):
    from updater import installed_release_integrity

    root, _, _ = installation

    original = (
        installed_release_integrity.verify_installed_files
    )

    calls = []

    def verify(root, expected):
        result = original(root, expected)

        calls.append(True)

        if len(calls) == 1:
            path = (
                root
                / "app/update_integrity_fixture.py"
            )

            path.write_bytes(b"changed after verification")

        return result

    monkeypatch.setattr(
        installed_release_integrity,
        "verify_installed_files",
        verify,
    )

    result = inspect(installation)

    assert result.status == "blocked"
    assert result.reason == "installed_release_changed"


def test_read_only_inspection(installation):
    root, _, _ = installation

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
