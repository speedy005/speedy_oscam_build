"""Release identity and manifest binding regression."""

from dataclasses import replace
import hashlib

import pytest

from installer.release_archive import REQUIRED_FILES

from installer.release_manifest import (
    FileRecord,
    ReleaseManifest,
    manifest_bytes,
)

from updater.release_identity import (
    ReleaseIdentity,
    ReleaseIdentityError,
)

from updater.release_manifest_binding import (
    ReleaseManifestBindingError,
    bind_release_manifest,
    compare_bound_release_documents,
)


def digest(document):
    return hashlib.sha256(document).hexdigest()


def record(path, content):
    return FileRecord(
        path=path,
        size=len(content),
        sha256=digest(content),
    )


def release(
    version,
    commit,
    *,
    extra=(),
    version_content=None,
):
    files = [
        record(
            path,
            (
                version_content
                if version_content is not None
                else version.encode("ascii") + b"\n"
            )
            if path == "VERSION"
            else path.encode("utf-8"),
        )
        for path in sorted(REQUIRED_FILES)
    ]

    files.extend(extra)

    manifest = ReleaseManifest(
        version=version,
        files=tuple(
            sorted(files, key=lambda item: item.path)
        ),
    )

    document = manifest_bytes(manifest)

    identity = ReleaseIdentity(
        version=version,
        tag="v" + version,
        commit_sha=commit * 40,
        manifest_sha256=digest(document),
    )

    return identity, document


@pytest.fixture
def installed():
    return release("1.0.0", "a")


@pytest.fixture
def available():
    return release(
        "1.1.0",
        "b",
        extra=(
            record(
                "app/update_binding_fixture.py",
                b"new file",
            ),
        ),
    )


def compare(installed, available, **kwargs):
    result = compare_bound_release_documents(
        *installed,
        *available,
        **kwargs,
    )

    assert result.manifest_binding_verified is True

    for field in (
        "release_authentication_verified",
        "installed_files_verified",
        "network_performed",
        "download_performed",
        "update_authorized",
        "update_performed",
        "production_authorized",
    ):
        assert getattr(result, field) is False

    return result


def test_valid_manifest_binding(installed):
    identity, document = installed

    result = bind_release_manifest(
        identity,
        document,
    )

    assert result.identity == identity
    assert result.manifest.version == identity.version
    assert result.document_sha256 == digest(document)
    assert result.manifest_hash_verified is True
    assert result.manifest_version_verified is True
    assert result.release_authentication_verified is False
    assert result.installed_files_verified is False
    assert result.update_authorized is False
    assert result.production_authorized is False


def test_new_release_comparison(installed, available):
    result = compare(installed, available)

    assert result.status == "update_available"
    assert result.action == "verify_release"
    assert result.update_candidate is True
    assert result.comparison.added_count == 1
    assert result.comparison.modified_count == 1

    assert result.comparison.modified[0].path == (
        "VERSION"
    )


def test_identical_release(installed):
    result = compare(installed, installed)

    assert result.status == "up_to_date"
    assert result.action == "none"
    assert result.update_candidate is False
    assert result.comparison.changed_count == 0


def test_older_release(installed, available):
    result = compare(available, installed)

    assert result.status == "older_release"
    assert result.action == "none"
    assert result.update_candidate is False


@pytest.mark.parametrize(
    "side",
    ["installed", "available"],
)
def test_wrong_manifest_checksum(
    installed, available, side
):
    identity, document = (
        installed if side == "installed"
        else available
    )

    damaged = (
        replace(
            identity,
            manifest_sha256="f" * 64,
        ),
        document,
    )

    with pytest.raises(
        ReleaseManifestBindingError,
        match="checksum mismatch",
    ):
        compare(
            damaged if side == "installed" else installed,
            damaged if side == "available" else available,
        )


@pytest.mark.parametrize(
    "side",
    ["installed", "available"],
)
def test_wrong_manifest_version(
    installed, available, side
):
    identity, document = (
        installed if side == "installed"
        else available
    )

    damaged = (
        replace(
            identity,
            version="9.0.0",
            tag="v9.0.0",
        ),
        document,
    )

    with pytest.raises(
        ReleaseManifestBindingError,
        match="version mismatch",
    ):
        compare(
            damaged if side == "installed" else installed,
            damaged if side == "available" else available,
        )


@pytest.mark.parametrize(
    "raw",
    [
        None,
        True,
        "",
        b"",
        bytearray(b"invalid"),
        b"x" * (16 * 1024 * 1024 + 1),
    ],
)
def test_invalid_document_type_or_size(
    installed, raw
):
    identity, _ = installed

    with pytest.raises(
        ReleaseManifestBindingError,
        match="Invalid release manifest document",
    ):
        bind_release_manifest(identity, raw)


@pytest.mark.parametrize(
    "raw",
    [b"invalid", b"{}", b"[]", b"\xff"],
)
def test_invalid_manifest_with_matching_hash(
    installed, raw
):
    identity, _ = installed

    identity = replace(
        identity,
        manifest_sha256=digest(raw),
    )

    with pytest.raises(
        ReleaseManifestBindingError,
        match="Invalid release manifest",
    ):
        bind_release_manifest(identity, raw)


def test_noncanonical_manifest(installed):
    identity, document = installed

    document += b"\n"

    identity = replace(
        identity,
        manifest_sha256=digest(document),
    )

    with pytest.raises(
        ReleaseManifestBindingError,
        match="Noncanonical",
    ):
        bind_release_manifest(identity, document)


@pytest.mark.parametrize(
    "changes",
    [
        {"repository": "other/repository"},
        {"tag": "v9.0.0"},
        {"commit_sha": "invalid"},
        {"manifest_sha256": "invalid"},
    ],
)
def test_invalid_release_identity(
    installed, changes
):
    identity, document = installed

    with pytest.raises(ReleaseIdentityError):
        bind_release_manifest(
            replace(identity, **changes),
            document,
        )


def test_same_version_changed_commit(installed):
    identity, document = installed

    available = (
        replace(identity, commit_sha="b" * 40),
        document,
    )

    result = compare(installed, available)

    assert result.status == "release_conflict"
    assert result.action == "blocked"
    assert result.update_candidate is False


def test_same_version_changed_manifest(installed):
    available = release(
        "1.0.0",
        "b",
        extra=(
            record(
                "app/update_binding_fixture.py",
                b"changed release",
            ),
        ),
    )

    result = compare(installed, available)

    assert result.status == "release_conflict"
    assert result.action == "blocked"
    assert result.comparison.added_count == 1
    assert result.update_candidate is False


def test_new_version_reused_commit(
    installed, available
):
    identity, document = available

    available = (
        replace(
            identity,
            commit_sha=installed[0].commit_sha,
        ),
        document,
    )

    result = compare(installed, available)

    assert result.status == "release_conflict"
    assert result.update_candidate is False


def test_new_version_without_file_changes():
    installed = release(
        "1.0.0",
        "a",
        version_content=b"same",
    )

    available = release(
        "1.1.0",
        "b",
        version_content=b"same",
    )

    result = compare(installed, available)

    assert result.comparison.changed_count == 0
    assert result.status == "release_conflict"
    assert result.action == "blocked"
    assert result.update_candidate is False


def test_swapped_manifest_documents(
    installed, available
):
    with pytest.raises(
        ReleaseManifestBindingError,
        match="checksum mismatch",
    ):
        compare(
            (installed[0], available[1]),
            (available[0], installed[1]),
        )


def test_documents_remain_unchanged(
    installed, available
):
    before = (
        digest(installed[1]),
        digest(available[1]),
    )

    compare(installed, available)

    assert before == (
        digest(installed[1]),
        digest(available[1]),
    )
