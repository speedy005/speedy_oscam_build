"""Offline tests for the independent patch catalog API."""

import hashlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import config
from app.api.routes.patches import router
from app.services.patch_manager.catalog import (
    inspect_local_patch,
    list_local_patches,
)


PATCH = (
    b"--- a/oscam.c\n"
    b"+++ b/oscam.c\n"
    b"@@ -1 +1 @@\n"
    b"-old\n"
    b"+new\n"
)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    root = tmp_path / "patches"
    root.mkdir()

    monkeypatch.setattr(config, "PATCH_DIR", root)

    app = FastAPI()
    app.include_router(router)

    with TestClient(app) as client:
        yield root, client


def test_empty_catalog(environment):
    root, client = environment

    response = client.get("/api/patches")

    assert response.status_code == 200
    assert response.json()["total"] == 0


def test_missing_catalog(environment):
    root, client = environment
    root.rmdir()

    response = client.get("/api/patches")

    assert response.status_code == 200
    assert response.json()["patches"] == []
    assert not root.exists()


def test_valid_patch(environment):
    root, client = environment

    (root / "emu.patch").write_bytes(PATCH)

    result = inspect_local_patch(root, "emu.patch")

    assert result["valid"]
    assert result["hunk_count"] == 1
    assert not result["binary"]


def test_patch_checksum(environment):
    root, client = environment

    (root / "emu.patch").write_bytes(PATCH)

    result = inspect_local_patch(root, "emu.patch")

    assert result["sha256"] == hashlib.sha256(
        PATCH
    ).hexdigest()

    assert result["size_bytes"] == len(PATCH)


def test_sorted_catalog(environment):
    root, client = environment

    for name in ("z.patch", "a.patch", "m.patch"):
        (root / name).write_bytes(PATCH)

    result = list_local_patches(root)

    assert [
        entry["name"]
        for entry in result["patches"]
    ] == ["a.patch", "m.patch", "z.patch"]


def test_invalid_patch_reported(environment):
    root, client = environment

    (root / "broken.patch").write_bytes(b"invalid")

    result = list_local_patches(root)

    assert result["invalid"] == 1
    assert result["valid"] == 0
    assert result["patches"][0]["error"]


def test_placeholder(environment):
    root, client = environment

    (root / "no.patch").write_bytes(b"")

    result = list_local_patches(root)

    assert result["placeholders"] == 1
    assert result["valid"] == 0
    assert result["invalid"] == 0


def test_empty_non_placeholder(environment):
    root, client = environment

    (root / "empty.patch").write_bytes(b"")

    assert list_local_patches(root)["invalid"] == 1


def test_unrelated_files_ignored(environment):
    root, client = environment

    (root / "notes.txt").write_bytes(b"notes")

    assert list_local_patches(root)["total"] == 0


def test_symlink_rejected(environment):
    root, client = environment

    outside = root.parent / "outside.patch"
    outside.write_bytes(PATCH)

    (root / "link.patch").symlink_to(outside)

    result = list_local_patches(root)

    assert result["invalid"] == 1
    assert outside.read_bytes() == PATCH


def test_hardlink_rejected(environment):
    root, client = environment

    outside = root.parent / "outside.patch"
    outside.write_bytes(PATCH)

    (root / "link.patch").hardlink_to(outside)

    assert list_local_patches(root)["invalid"] == 1


def test_catalog_api(environment):
    root, client = environment

    (root / "emu.patch").write_bytes(PATCH)

    response = client.get("/api/patches")

    assert response.status_code == 200
    assert response.json()["valid"] == 1


def test_detail_api(environment):
    root, client = environment

    (root / "emu.patch").write_bytes(PATCH)

    response = client.get("/api/patches/emu.patch")

    assert response.status_code == 200
    assert response.json()["name"] == "emu.patch"
    assert response.json()["valid"]


def test_missing_patch(environment):
    root, client = environment

    response = client.get("/api/patches/missing.patch")

    assert response.status_code == 404


@pytest.mark.parametrize(
    "name",
    [
        "bad.txt",
        "bad..patch",
        "CON.patch",
        "bad%5Cname.patch",
        "bad%20name.patch",
    ],
)
def test_invalid_filename(environment, name):
    root, client = environment

    response = client.get("/api/patches/" + name)

    assert response.status_code == 400


def test_catalog_does_not_modify_patch(environment):
    root, client = environment

    path = root / "emu.patch"
    path.write_bytes(PATCH)

    before = path.stat()

    client.get("/api/patches")
    client.get("/api/patches/emu.patch")

    after = path.stat()

    assert path.read_bytes() == PATCH
    assert before.st_mtime_ns == after.st_mtime_ns


def test_no_absolute_path_in_response(environment):
    root, client = environment

    (root / "emu.patch").write_bytes(PATCH)

    response = client.get("/api/patches")

    assert str(root) not in response.text
