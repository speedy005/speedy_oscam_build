"""Offline tests for independent local patch import."""

import hashlib

import pytest

from app.services.patch_manager.local_import import (
    import_local_patch,
)
from app.services.patch_manager.download_storage import (
    PatchStorageError,
)

from tests.test_patch_manager_catalog_api import (
    environment,
    PATCH,
)


HEADERS = {
    "Content-Type": "application/octet-stream"
}


@pytest.mark.parametrize(
    "name",
    [
        "oscam-emu.patch",
        "oscam-icam.patch",
        "speedy005.patch",
        "oscam-emu-icam.patch",
        "my-custom.patch",
    ],
)
def test_import_supported_names(environment, name):
    root, client = environment

    result = import_local_patch(root, name, PATCH)

    assert result.name == name
    assert not result.replaced
    assert (root / name).read_bytes() == PATCH


def test_import_checksum(environment):
    root, client = environment

    result = import_local_patch(
        root, "oscam-emu.patch", PATCH
    )

    assert result.sha256 == hashlib.sha256(
        PATCH
    ).hexdigest()


def test_duplicate_preserved(environment):
    root, client = environment

    path = root / "oscam-emu.patch"
    path.write_bytes(PATCH)

    with pytest.raises(
        PatchStorageError, match="already exists"
    ):
        import_local_patch(
            root,
            path.name,
            PATCH.replace(b"+new", b"+other"),
        )

    assert path.read_bytes() == PATCH


def test_explicit_service_overwrite(environment):
    root, client = environment

    path = root / "oscam-emu.patch"
    path.write_bytes(PATCH)

    changed = PATCH.replace(b"+new", b"+other")

    result = import_local_patch(
        root,
        path.name,
        changed,
        overwrite=True,
    )

    assert result.replaced
    assert path.read_bytes() == changed


@pytest.mark.parametrize(
    "data",
    [b"", b"invalid patch", b"\x00"],
)
def test_invalid_content(environment, data):
    root, client = environment

    with pytest.raises(PatchStorageError):
        import_local_patch(
            root, "invalid.patch", data
        )

    assert list(root.iterdir()) == []


def test_import_symlink_rejected(environment):
    root, client = environment

    outside = root.parent / "outside.patch"
    outside.write_bytes(PATCH)

    (root / "emu.patch").symlink_to(outside)

    with pytest.raises(PatchStorageError):
        import_local_patch(root, "emu.patch", PATCH)

    assert outside.read_bytes() == PATCH


def test_import_api(environment):
    root, client = environment

    response = client.post(
        "/api/patches/import/oscam-emu.patch",
        content=PATCH,
        headers=HEADERS,
    )

    assert response.status_code == 201
    assert response.json()["name"] == "oscam-emu.patch"
    assert (root / "oscam-emu.patch").read_bytes() == PATCH


def test_import_visible_in_catalog(environment):
    root, client = environment

    response = client.post(
        "/api/patches/import/oscam-emu.patch",
        content=PATCH,
        headers=HEADERS,
    )

    assert response.status_code == 201

    catalog = client.get("/api/patches").json()

    assert catalog["total"] == 1
    assert catalog["valid"] == 1


def test_api_duplicate_conflict(environment):
    root, client = environment

    path = root / "oscam-emu.patch"
    path.write_bytes(PATCH)

    response = client.post(
        "/api/patches/import/oscam-emu.patch",
        content=PATCH,
        headers=HEADERS,
    )

    assert response.status_code == 409
    assert path.read_bytes() == PATCH


def test_api_invalid_content(environment):
    root, client = environment

    response = client.post(
        "/api/patches/import/invalid.patch",
        content=b"invalid",
        headers=HEADERS,
    )

    assert response.status_code == 422
    assert list(root.iterdir()) == []


def test_api_invalid_name(environment):
    root, client = environment

    response = client.post(
        "/api/patches/import/bad.txt",
        content=PATCH,
        headers=HEADERS,
    )

    assert response.status_code == 400


def test_api_wrong_content_type(environment):
    root, client = environment

    response = client.post(
        "/api/patches/import/emu.patch",
        json={"patch": "invalid"},
    )

    assert response.status_code == 415


def test_api_size_limit(environment, monkeypatch):
    root, client = environment

    from app.api.routes import patches

    monkeypatch.setattr(
        patches, "MAX_DOWNLOAD_BYTES", 10
    )

    response = client.post(
        "/api/patches/import/emu.patch",
        content=PATCH,
        headers=HEADERS,
    )

    assert response.status_code == 413
    assert list(root.iterdir()) == []


def test_no_temporary_files_remaining(environment):
    root, client = environment

    import_local_patch(root, "emu.patch", PATCH)

    assert sorted(
        path.name for path in root.iterdir()
    ) == ["emu.patch"]
