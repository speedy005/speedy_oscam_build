"""Offline patch profile API tests."""

import hashlib
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import patch_profiles


URL = "/api/patch-profiles"

FIRST = (
    b"--- a/oscam.c\n"
    b"+++ b/oscam.c\n"
    b"@@ -1 +1 @@\n"
    b"-original\n"
    b"+emu\n"
)

SECOND = (
    b"--- a/oscam.c\n"
    b"+++ b/oscam.c\n"
    b"@@ -1 +1 @@\n"
    b"-emu\n"
    b"+icam\n"
)


@pytest.fixture
def env(tmp_path, monkeypatch):
    profiles = tmp_path / "profiles"
    patches = tmp_path / "patches"

    patches.mkdir()

    monkeypatch.setattr(
        patch_profiles.config,
        "PROFILE_DIR",
        profiles,
    )

    monkeypatch.setattr(
        patch_profiles.config,
        "PATCH_DIR",
        patches,
    )

    selected = []

    for name, data in (
        ("oscam-emu.patch", FIRST),
        ("oscam-icam.patch", SECOND),
    ):
        (patches / name).write_bytes(data)

        selected.append({
            "name": name,
            "sha256": hashlib.sha256(
                data
            ).hexdigest(),
        })

    payload = {
        "name": "OSCam-Emu-Icam",
        "description": "Lokales Testprofil",
        "webif": True,
        "patches": selected,
    }

    app = FastAPI()
    app.include_router(patch_profiles.router)

    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            profiles=profiles / "patches",
            patches=patches,
            payload=payload,
        )


def create(env):
    response = env.client.post(
        URL, json=env.payload
    )

    assert response.status_code == 201

    return response.json()


def test_empty_list(env):
    result = env.client.get(URL).json()

    assert result["count"] == 0
    assert result["profiles"] == []


def test_create(env):
    result = create(env)

    assert result["name"] == env.payload["name"]
    assert result["schema_version"] == 1
    assert result["webif"] is True

    assert (
        env.profiles / (result["id"] + ".json")
    ).is_file()


def test_read(env):
    result = create(env)

    response = env.client.get(
        URL + "/" + result["id"]
    )

    assert response.status_code == 200
    assert response.json() == result


def test_list(env):
    result = create(env)

    response = env.client.get(URL)

    assert response.status_code == 200
    assert response.json()["count"] == 1
    assert response.json()["profiles"] == [result]


def test_order_preserved(env):
    result = create(env)

    assert result["patches"] == (
        env.payload["patches"]
    )


def test_update(env):
    result = create(env)

    payload = {
        **env.payload,
        "name": "OSCam-Emu",
        "patches": env.payload["patches"][:1],
        "webif": False,
    }

    response = env.client.put(
        URL + "/" + result["id"],
        json=payload,
    )

    assert response.status_code == 200
    assert response.json()["id"] == result["id"]
    assert response.json()["name"] == "OSCam-Emu"
    assert not response.json()["webif"]
    assert len(response.json()["patches"]) == 1


def test_duplicate(env):
    result = create(env)

    response = env.client.post(
        URL + "/" + result["id"] + "/duplicate"
    )

    assert response.status_code == 201

    duplicate = response.json()

    assert duplicate["id"] != result["id"]
    assert duplicate["patches"] == result["patches"]
    assert env.client.get(URL).json()["count"] == 2


def test_delete_preserves_patches(env):
    result = create(env)

    response = env.client.delete(
        URL + "/" + result["id"]
    )

    assert response.status_code == 200
    assert response.json()["deleted"]
    assert env.client.get(URL).json()["count"] == 0

    assert (
        env.patches / "oscam-emu.patch"
    ).read_bytes() == FIRST

    assert (
        env.patches / "oscam-icam.patch"
    ).read_bytes() == SECOND


def test_export_import(env):
    result = create(env)

    exported = env.client.get(
        URL + "/" + result["id"] + "/export"
    )

    assert exported.status_code == 200
    assert "id" not in exported.json()

    imported = env.client.post(
        URL + "/import",
        json=exported.json(),
    )

    assert imported.status_code == 201
    assert imported.json()["id"] != result["id"]
    assert imported.json()["patches"] == result["patches"]


def test_import_without_local_patches(env):
    (env.patches / "oscam-emu.patch").unlink()

    response = env.client.post(
        URL + "/import",
        json=env.payload,
    )

    assert response.status_code == 201

    profile_id = response.json()["id"]

    validation = env.client.post(
        URL + "/" + profile_id + "/validate"
    )

    assert validation.status_code in (404, 422)


def test_validate(env):
    result = create(env)

    response = env.client.post(
        URL + "/" + result["id"] + "/validate"
    )

    assert response.status_code == 200
    assert response.json()["successful"]
    assert response.json()["count"] == 2
    assert not response.json()["executed"]


def test_changed_patch_rejected(env):
    result = create(env)

    (env.patches / "oscam-emu.patch").write_bytes(
        FIRST.replace(b"+emu", b"+other")
    )

    response = env.client.post(
        URL + "/" + result["id"] + "/validate"
    )

    assert response.status_code == 422


def test_invalid_checksum_rejected(env):
    env.payload["patches"][0]["sha256"] = "0" * 64

    response = env.client.post(
        URL, json=env.payload
    )

    assert response.status_code == 422


def test_duplicate_patch_rejected(env):
    env.payload["patches"].append(
        env.payload["patches"][0]
    )

    response = env.client.post(
        URL, json=env.payload
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    "changes",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "a" * 101},
        {"description": "a" * 2001},
        {"webif": "true"},
        {"schema_version": 2},
        {"patches": []},
        {"command": "unexpected"},
        {"id": "a" * 32},
    ],
)
def test_invalid_payload(env, changes):
    response = env.client.post(
        URL,
        json={**env.payload, **changes},
    )

    assert response.status_code == 422


def test_unknown_profile(env):
    response = env.client.get(
        URL + "/" + "0" * 32
    )

    assert response.status_code == 404


def test_invalid_profile_id(env):
    response = env.client.get(
        URL + "/invalid"
    )

    assert response.status_code == 422


def test_corrupted_profile(env):
    result = create(env)

    path = env.profiles / (
        result["id"] + ".json"
    )

    path.write_text("invalid JSON")

    response = env.client.get(URL)

    assert response.status_code == 200
    assert response.json()["count"] == 0
    assert len(response.json()["invalid"]) == 1


def test_symlink_profile_rejected(env, tmp_path):
    result = create(env)

    path = env.profiles / (
        result["id"] + ".json"
    )

    external = tmp_path / "external.json"
    external.write_bytes(path.read_bytes())

    path.unlink()
    path.symlink_to(external)

    response = env.client.get(
        URL + "/" + result["id"]
    )

    assert response.status_code in (422, 503)

    assert external.is_file()


def test_symlink_directory_rejected(env, tmp_path):
    external = tmp_path / "external"
    external.mkdir()

    env.profiles.parent.mkdir()
    env.profiles.symlink_to(
        external, target_is_directory=True
    )

    response = env.client.post(
        URL, json=env.payload
    )

    assert response.status_code == 422
    assert list(external.iterdir()) == []


def test_no_temporary_files_remaining(env):
    create(env)

    assert not list(
        env.profiles.glob(".profile-*")
    )
