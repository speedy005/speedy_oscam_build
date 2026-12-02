from dataclasses import replace
import hashlib

import pytest

from installer.release_manifest import (
    FileRecord,
    ReleaseManifest,
)

from installer.installation_trust import (
    InstallationTrustError,
    verify_dependency_documents,
)


REQUIREMENTS = b"example==1.0\n"

LOCK = (
    "example==1.0 --hash=sha256:"
    + "a" * 64
    + "\n"
).encode("ascii")


def entry(name, content):
    return FileRecord(
        path=name,
        size=len(content),
        sha256=hashlib.sha256(
            content
        ).hexdigest(),
    )


@pytest.fixture
def manifest():
    return ReleaseManifest(
        version="1.0.0",
        files=(
            entry("requirements.txt", REQUIREMENTS),
            entry("requirements.lock", LOCK),
        ),
    )


def verify(manifest, requirements=REQUIREMENTS, lock=LOCK):
    return verify_dependency_documents(
        manifest,
        requirements,
        lock,
    )


def test_valid_documents(manifest):
    result = verify(manifest)

    assert result.manifest_binding_verified is True
    assert result.release_authentication_verified is False
    assert result.installation_authorized is False
    assert result.network_authorized is False


def test_release_version(manifest):
    assert verify(manifest).version == "1.0.0"


def test_requirements_preserved(manifest):
    assert verify(manifest).requirements == REQUIREMENTS


def test_lock_preserved(manifest):
    assert verify(manifest).lock_document == LOCK


def test_requirements_digest(manifest):
    assert verify(manifest).requirements_sha256 == (
        hashlib.sha256(REQUIREMENTS).hexdigest()
    )


def test_lock_digest(manifest):
    assert verify(manifest).lock_sha256 == (
        hashlib.sha256(LOCK).hexdigest()
    )


def test_canonical_lock(manifest):
    assert verify(manifest).canonical_lock == LOCK


@pytest.mark.parametrize(
    "index",
    [0, 1],
)
def test_missing_document(manifest, index):
    changed = replace(
        manifest,
        files=(manifest.files[index],),
    )

    with pytest.raises(
        InstallationTrustError,
        match="Missing release dependency document",
    ):
        verify(changed)


@pytest.mark.parametrize(
    "index",
    [0, 1],
)
def test_duplicate_document(manifest, index):
    changed = replace(
        manifest,
        files=manifest.files + (
            manifest.files[index],
        ),
    )

    with pytest.raises(
        InstallationTrustError,
        match="Duplicate manifest entry",
    ):
        verify(changed)


@pytest.mark.parametrize(
    "index",
    [0, 1],
)
def test_wrong_document_size(manifest, index):
    entries = list(manifest.files)

    entries[index] = replace(
        entries[index],
        size=entries[index].size + 1,
    )

    changed = replace(
        manifest,
        files=tuple(entries),
    )

    with pytest.raises(
        InstallationTrustError,
        match="size mismatch",
    ):
        verify(changed)


@pytest.mark.parametrize(
    "index",
    [0, 1],
)
def test_wrong_document_hash(manifest, index):
    entries = list(manifest.files)

    entries[index] = replace(
        entries[index],
        sha256="f" * 64,
    )

    changed = replace(
        manifest,
        files=tuple(entries),
    )

    with pytest.raises(
        InstallationTrustError,
        match="SHA256 mismatch",
    ):
        verify(changed)


def test_modified_lock(manifest):
    changed = LOCK.replace(
        b"a" * 64,
        b"b" * 64,
    )

    with pytest.raises(
        InstallationTrustError,
        match="SHA256 mismatch",
    ):
        verify(manifest, lock=changed)


def test_modified_requirements(manifest):
    with pytest.raises(InstallationTrustError):
        verify(
            manifest,
            requirements=b"example==2.0\n",
        )


def test_invalid_lock(manifest):
    with pytest.raises(InstallationTrustError):
        verify(manifest, lock=b"invalid")


def test_empty_lock(manifest):
    with pytest.raises(InstallationTrustError):
        verify(manifest, lock=b"")


def test_empty_requirements(manifest):
    with pytest.raises(InstallationTrustError):
        verify(manifest, requirements=b"")


@pytest.mark.parametrize(
    "value",
    [None, {}, [], "invalid", 123],
)
def test_invalid_manifest(value):
    with pytest.raises(InstallationTrustError):
        verify(value)


@pytest.mark.parametrize(
    "name",
    [
        "Requirements.txt",
        "./requirements.txt",
        "foreign/requirements.txt",
        "../requirements.txt",
    ],
)
def test_document_path_identity(manifest, name):
    changed = replace(
        manifest,
        files=(
            replace(manifest.files[0], path=name),
            manifest.files[1],
        ),
    )

    with pytest.raises(
        InstallationTrustError,
        match="Missing release dependency document",
    ):
        verify(changed)


def test_additional_release_files(manifest):
    changed = replace(
        manifest,
        files=manifest.files + (
            entry("VERSION", b"1.0.0\n"),
            entry("app/main.py", b"# fixture\n"),
        ),
    )

    assert verify(changed).manifest_binding_verified


def test_canonicalization_preserves_original_identity():
    raw = b"# Release dependency lock\n" + LOCK

    manifest = ReleaseManifest(
        version="1.0.0",
        files=(
            entry("requirements.txt", REQUIREMENTS),
            entry("requirements.lock", raw),
        ),
    )

    result = verify(manifest, lock=raw)

    assert result.lock_document == raw
    assert result.canonical_lock == LOCK

    assert result.lock_sha256 == (
        hashlib.sha256(raw).hexdigest()
    )


def test_no_execution_or_network(
    manifest, monkeypatch
):
    import subprocess
    import socket
    import os

    def forbidden(*args, **kwargs):
        pytest.fail(
            "Execution or network prohibited."
        )

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(os, "system", forbidden)

    verify(manifest)


def test_no_files_created(manifest, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    verify(manifest)

    assert list(tmp_path.iterdir()) == []
