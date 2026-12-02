"""Offline transactional repatch API tests."""

import hashlib
from unittest.mock import Mock

import pytest

from app.api.routes import builds
from app.services.patch_manager.marker import (
    read_patch_marker,
)
from app.services.patch_manager.integrity import (
    snapshot_workspace,
)

from tests.test_patch_manager_restore_api import (
    ready,
    clean_reservations,
    simulate_patch,
)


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
def environment(ready, tmp_path, monkeypatch):
    patch_dir = tmp_path / "patches"
    patch_dir.mkdir()

    selected = []

    for name, data in (
        ("oscam-emu.patch", FIRST),
        ("oscam-icam.patch", SECOND),
    ):
        (patch_dir / name).write_bytes(data)

        selected.append({
            "name": name,
            "sha256": hashlib.sha256(
                data
            ).hexdigest(),
        })

    monkeypatch.setattr(
        builds.config, "PATCH_DIR", patch_dir
    )

    monkeypatch.setattr(
        builds, "run_patch_process", simulate_patch
    )

    ready.patch_dir = patch_dir
    ready.selected = selected

    ready.url = ready.url.rsplit(
        "/", 1
    )[0] + "/repatch"

    return ready


def request(env, selected=None, **options):
    if selected is None:
        selected = env.selected

    return env.client.post(
        env.url,
        json={
            "patches": selected,
            **options,
        },
    )


def content(env):
    return (
        env.workspace / "oscam.c"
    ).read_bytes()


def test_preview_default(environment):
    env = environment
    before = snapshot_workspace(env.workspace)

    response = request(env)

    assert response.status_code == 200
    result = response.json()

    assert result["successful"]
    assert not result["published"]
    assert not result["workspace_modified"]
    assert result["mode"] == "preview"

    assert snapshot_workspace(
        env.workspace
    ) == before


def test_repatch_success(environment):
    env = environment

    response = request(env, publish=True)

    assert response.status_code == 200
    result = response.json()

    assert result["successful"]
    assert result["published"]
    assert result["workspace_modified"]
    assert content(env) == b"icam\n"


def test_replace_patch_combination(environment):
    env = environment

    first = request(
        env,
        selected=env.selected[:1],
        publish=True,
    )

    assert first.status_code == 200
    assert first.json()["successful"]
    assert content(env) == b"emu\n"

    second = request(env, publish=True)

    assert second.status_code == 200
    assert second.json()["successful"]
    assert second.json()["previously_patched"]
    assert content(env) == b"icam\n"


def test_replace_with_smaller_selection(environment):
    env = environment

    assert request(
        env, publish=True
    ).json()["successful"]

    response = request(
        env,
        selected=env.selected[:1],
        publish=True,
    )

    assert response.status_code == 200
    assert response.json()["successful"]
    assert content(env) == b"emu\n"


def test_marker_updated(environment):
    env = environment

    response = request(env, publish=True)
    assert response.status_code == 200

    marker = read_patch_marker(env.workspace)

    assert marker is not None

    assert [
        item.name for item in marker.patches
    ] == [
        item["name"] for item in env.selected
    ]


def test_failed_repatch_preserves_previous_state(
    environment,
):
    env = environment

    assert request(
        env, publish=True
    ).json()["successful"]

    before = snapshot_workspace(env.workspace)

    response = request(
        env,
        selected=list(reversed(env.selected)),
        publish=True,
    )

    assert response.status_code == 200
    assert not response.json()["successful"]
    assert not response.json()["published"]

    assert snapshot_workspace(
        env.workspace
    ) == before


def test_backup_remains_unchanged(environment):
    env = environment
    tree = env.stored.path / "workspace"

    before = snapshot_workspace(tree)

    assert request(
        env, publish=True
    ).json()["successful"]

    assert snapshot_workspace(tree) == before


def test_binding_remains_unchanged(environment):
    env = environment

    assert request(
        env, publish=True
    ).json()["successful"]

    session = env.monitor.get_session(
        env.build_id
    )

    assert session["patch_backup_id"] == (
        env.stored.backup_id
    )


def test_corrupted_backup_rejected(environment):
    env = environment

    (
        env.stored.path / "workspace" / "oscam.c"
    ).write_bytes(b"corrupted")

    response = request(env, publish=True)

    assert response.status_code == 422
    assert content(env) == b"modified\n"


def test_invalid_checksum_rejected(environment):
    env = environment

    selected = [
        {
            **env.selected[0],
            "sha256": "0" * 64,
        }
    ]

    response = request(
        env, selected=selected, publish=True
    )

    assert response.status_code == 422
    assert content(env) == b"modified\n"


def test_patch_changed_after_selection(
    environment, monkeypatch
):
    from app.services.patch_manager import (
        build_repatch,
    )

    env = environment
    original = build_repatch.prepare_patch_selection

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)

        (
            env.patch_dir / "oscam-emu.patch"
        ).write_bytes(
            FIRST.replace(b"+emu", b"+other")
        )

        return result

    monkeypatch.setattr(
        build_repatch,
        "prepare_patch_selection",
        changed,
    )

    runner = Mock()

    monkeypatch.setattr(
        builds, "run_patch_process", runner
    )

    response = request(env, publish=True)

    if response.status_code == 200:
        assert not response.json()["successful"]
        assert not response.json()["published"]
    else:
        assert response.status_code == 422

    runner.assert_not_called()
    assert content(env) == b"modified\n"


def test_build_conflict(environment):
    env = environment

    assert builds._reserve_build_start(
        env.build_id
    )

    response = request(env, publish=True)

    assert response.status_code == 409


def test_patch_conflict(environment):
    env = environment

    assert builds._reserve_patch_operation(
        env.build_id
    )

    response = request(env, publish=True)

    assert response.status_code == 409


def test_reservation_released(environment):
    env = environment

    assert request(
        env, publish=True
    ).json()["successful"]

    assert builds._reserve_build_start(
        env.build_id
    )


def test_finished_session_rejected(environment):
    env = environment

    env.monitor.finish(
        env.build_id, success=True
    )

    assert request(
        env, publish=True
    ).status_code == 409


def test_unassigned_backup_rejected(
    environment, monkeypatch
):
    env = environment
    original = env.monitor.get_session

    def session(build_id):
        result = original(build_id)
        result["patch_backup_id"] = None
        return result

    monkeypatch.setattr(
        env.monitor, "get_session", session
    )

    assert request(
        env, publish=True
    ).status_code == 422


@pytest.mark.parametrize(
    "options",
    [
        {"publish": "true"},
        {"publish": 1},
        {"publish": None},
        {"backup_id": "a" * 64},
        {"workspace": "/tmp/external"},
        {"backup_dir": "/tmp/external"},
        {"webif": "true"},
        {"timeout_seconds": 0},
    ],
)
def test_invalid_options(environment, options):
    env = environment

    assert request(
        env, **options
    ).status_code == 422

    assert content(env) == b"modified\n"


def test_empty_selection(environment):
    env = environment

    assert request(
        env,
        selected=[],
        publish=True,
    ).status_code == 422
