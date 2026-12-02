"""Offline tests for S3 patch markers."""

import hashlib
import json
import os

import pytest

from app.services.patch_manager.marker import (
    MARKER_NAME,
    AppliedPatch,
    PatchMarker,
    PatchMarkerError,
    read_patch_marker,
    mark_patched,
    is_patched,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
)


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    return root


@pytest.fixture
def patches():
    return (
        AppliedPatch(
            "oscam-emu.patch",
            hashlib.sha256(b"emu").hexdigest(),
        ),
        AppliedPatch(
            "icam.patch",
            hashlib.sha256(b"icam").hexdigest(),
        ),
    )


def test_unpatched_workspace(workspace):
    assert read_patch_marker(workspace) is None
    assert not is_patched(workspace)


def test_create_marker(workspace, patches):
    marker = mark_patched(workspace, patches)

    assert marker.patches == patches
    assert (workspace / MARKER_NAME).is_file()


def test_read_marker(workspace, patches):
    original = mark_patched(workspace, patches)
    loaded = read_patch_marker(workspace)

    assert loaded == original


def test_patched_workspace(workspace, patches):
    mark_patched(workspace, patches)

    assert is_patched(workspace)


def test_nitro_text(patches):
    marker = PatchMarker(patches)

    assert marker.nitro_text() == (
        r"oscam-emu.patch\n\t\ticam.patch"
    )


def test_single_patch(patches):
    marker = PatchMarker(patches[:1])

    assert marker.nitro_text() == "oscam-emu.patch"


def test_json_format(workspace, patches):
    mark_patched(workspace, patches)

    data = json.loads(
        (workspace / MARKER_NAME).read_text()
    )

    assert data["version"] == 1
    assert len(data["patches"]) == 2

    assert data["patches"][0]["name"] == (
        "oscam-emu.patch"
    )

    assert data["patches"][0]["sha256"] == (
        patches[0].sha256
    )


def test_existing_marker_not_overwritten(
    workspace, patches
):
    mark_patched(workspace, patches)

    target = workspace / MARKER_NAME
    before = target.read_bytes()

    with pytest.raises(PatchMarkerError):
        mark_patched(workspace, patches[:1])

    assert target.read_bytes() == before


def test_empty_marker_rejected(workspace):
    with pytest.raises(PatchMarkerError):
        mark_patched(workspace, ())


def test_duplicate_patch_rejected(patches):
    with pytest.raises(PatchMarkerError):
        PatchMarker((patches[0], patches[0]))


def test_case_insensitive_duplicate(patches):
    duplicate = AppliedPatch(
        "OSCAM-EMU.patch",
        patches[0].sha256,
    )

    with pytest.raises(PatchMarkerError):
        PatchMarker((patches[0], duplicate))


@pytest.mark.parametrize("name", [
    "../test.patch",
    "/test.patch",
    "sub/test.patch",
    "test.txt",
    "test..patch",
    "test name.patch",
    'test".patch',
    "",
])
def test_invalid_patch_name(name):
    with pytest.raises(PatchMarkerError):
        AppliedPatch(name, "a" * 64)


@pytest.mark.parametrize("checksum", [
    "",
    "a" * 63,
    "a" * 65,
    "g" * 64,
    None,
])
def test_invalid_checksum(checksum):
    with pytest.raises(PatchMarkerError):
        AppliedPatch("test.patch", checksum)


@pytest.mark.parametrize("content", [
    b"",
    b"not json",
    b"{}",
    b"[]",
    b'{"version":2,"patches":[]}',
    b'{"version":true,"patches":[]}',
    b'{"version":1,"patches":[]}',
])
def test_invalid_marker(workspace, content):
    (workspace / MARKER_NAME).write_bytes(content)

    with pytest.raises(PatchMarkerError):
        read_patch_marker(workspace)


def test_marker_symlink_rejected(workspace):
    target = workspace.parent / "outside"
    target.write_bytes(b"original")

    (workspace / MARKER_NAME).symlink_to(target)

    with pytest.raises(PatchTransactionError):
        read_patch_marker(workspace)

    assert target.read_bytes() == b"original"


def test_marker_hardlink_rejected(workspace):
    target = workspace.parent / "outside"
    target.write_bytes(b"original")

    os.link(target, workspace / MARKER_NAME)

    with pytest.raises(PatchTransactionError):
        read_patch_marker(workspace)


def test_marker_permissions(workspace, patches):
    mark_patched(workspace, patches)

    assert (
        (workspace / MARKER_NAME).stat().st_mode
        & 0o777
    ) == 0o600


def test_oversized_marker(workspace):
    (workspace / MARKER_NAME).write_bytes(
        b"x" * (1024 * 1024 + 1)
    )

    with pytest.raises(PatchMarkerError):
        read_patch_marker(workspace)
