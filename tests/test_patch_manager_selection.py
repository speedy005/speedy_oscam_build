"""Offline tests for ordered patch selection."""

import hashlib

import pytest

from tests.test_patch_manager_catalog_api import (
    environment,
    PATCH,
)

from app.services.patch_manager.selection import (
    prepare_patch_selection,
    PatchSelectionError,
)


CHECKSUM = hashlib.sha256(PATCH).hexdigest()


def entry(name, checksum=CHECKSUM):
    return {
        "name": name,
        "sha256": checksum,
    }


@pytest.fixture
def prepared(environment):
    root, client = environment

    names = [
        "oscam-emu.patch",
        "oscam-icam.patch",
        "speedy005.patch",
    ]

    for name in names:
        (root / name).write_bytes(PATCH)

    return root, client, names


def test_selected_order(prepared):
    root, client, names = prepared

    result = prepare_patch_selection(
        root, [entry(name) for name in names]
    )

    assert [
        patch["name"]
        for patch in result["patches"]
    ] == names


def test_reverse_order(prepared):
    root, client, names = prepared

    names = list(reversed(names))

    result = prepare_patch_selection(
        root, [entry(name) for name in names]
    )

    assert [
        patch["name"]
        for patch in result["patches"]
    ] == names


def test_positions(prepared):
    root, client, names = prepared

    result = prepare_patch_selection(
        root, [entry(name) for name in names]
    )

    assert [
        patch["position"]
        for patch in result["patches"]
    ] == [1, 2, 3]


def test_total_size(prepared):
    root, client, names = prepared

    result = prepare_patch_selection(
        root, [entry(name) for name in names]
    )

    assert result["total_size_bytes"] == 3 * len(PATCH)
    assert result["total_hunks"] == 3


def test_duplicate_rejected(prepared):
    root, client, names = prepared

    with pytest.raises(
        PatchSelectionError, match="Duplicate"
    ):
        prepare_patch_selection(
            root,
            [entry(names[0]), entry(names[0])],
        )


def test_casefold_duplicate_rejected(prepared):
    root, client, names = prepared

    with pytest.raises(
        PatchSelectionError, match="Duplicate"
    ):
        prepare_patch_selection(
            root,
            [
                entry(names[0]),
                entry("OSCAM-EMU.patch"),
            ],
        )


def test_changed_checksum(prepared):
    root, client, names = prepared

    (root / names[0]).write_bytes(
        PATCH.replace(b"+new", b"+other")
    )

    with pytest.raises(
        PatchSelectionError, match="checksum changed"
    ):
        prepare_patch_selection(
            root, [entry(names[0])]
        )


def test_placeholder_rejected(prepared):
    root, client, names = prepared

    (root / "no.patch").write_bytes(b"")

    with pytest.raises(PatchSelectionError):
        prepare_patch_selection(
            root,
            [
                entry(
                    "no.patch",
                    hashlib.sha256(b"").hexdigest(),
                )
            ],
        )


@pytest.mark.parametrize(
    "selection",
    [
        [],
        None,
        "oscam-emu.patch",
        [{}],
        [{"name": "oscam-emu.patch"}],
        [entry("oscam-emu.patch", "invalid")],
        [entry("oscam-emu.patch", "A" * 64)],
        [entry("oscam-emu.patch")] * 101,
    ],
)
def test_invalid_selection(prepared, selection):
    root, client, names = prepared

    with pytest.raises(PatchSelectionError):
        prepare_patch_selection(root, selection)


def test_api_selection(prepared):
    root, client, names = prepared

    response = client.post(
        "/api/patches/selection",
        json={
            "patches": [
                entry(name) for name in names
            ]
        },
    )

    assert response.status_code == 200
    assert response.json()["successful"]
    assert response.json()["count"] == 3
    assert response.json()["executed"] is False


def test_api_missing_patch(prepared):
    root, client, names = prepared

    response = client.post(
        "/api/patches/selection",
        json={"patches": [entry("missing.patch")]},
    )

    assert response.status_code == 422


def test_api_wrong_checksum(prepared):
    root, client, names = prepared

    response = client.post(
        "/api/patches/selection",
        json={
            "patches": [entry(names[0], "0" * 64)]
        },
    )

    assert response.status_code == 422


def test_api_unknown_fields(prepared):
    root, client, names = prepared

    response = client.post(
        "/api/patches/selection",
        json={
            "patches": [entry(names[0])],
            "execute": True,
        },
    )

    assert response.status_code == 422


def test_api_invalid_path(prepared):
    root, client, names = prepared

    response = client.post(
        "/api/patches/selection",
        json={
            "patches": [entry("../outside.patch")]
        },
    )

    assert response.status_code == 422


def test_selection_does_not_modify_files(prepared):
    root, client, names = prepared

    before = {
        name: (root / name).stat().st_mtime_ns
        for name in names
    }

    prepare_patch_selection(
        root, [entry(name) for name in names]
    )

    for name in names:
        assert (root / name).read_bytes() == PATCH
        assert (
            (root / name).stat().st_mtime_ns
            == before[name]
        )

    assert len(list(root.iterdir())) == 3
