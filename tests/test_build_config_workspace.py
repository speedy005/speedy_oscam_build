"""Offline tests for configuration workspace access."""

import os
from types import SimpleNamespace

import pytest

from app.services.build_engine.config_editor import (
    ConfigEditorError,
    MAX_CONFIG_BYTES,
)

from app.services.build_engine.config_workspace import (
    open_config_directory,
    read_config_file,
    read_workspace_configuration,
    inspect_build_configuration,
    preview_build_configuration,
)

from app.services.patch_manager.build_access import (
    PatchBuildAccessError,
)

from app.services.patch_manager.workspace_lock import (
    lock_workspace,
    WorkspaceBusyError,
)


BUILD_ID = "a" * 32

HEADER = (
    "#define WEBIF 1\n"
    "//#define WITH_DEBUG 1\n"
)

SCRIPT = (
    'addons="WEBIF WITH_DEBUG"\n'
    'protocols=""\n'
    'readers=""\n'
    'card_readers=""\n'
)


@pytest.fixture
def ready(tmp_path):
    root = tmp_path / BUILD_ID
    root.mkdir()

    (root / "config.h").write_text(HEADER)
    (root / "config.sh").write_text(SCRIPT)

    session = {
        "status": "running",
        "workspace_path": str(root),
    }

    reserved = set()

    def reserve(build_id):
        if build_id in reserved:
            return False
        reserved.add(build_id)
        return True

    def release(build_id):
        reserved.discard(build_id)

    access = {
        "monitor": SimpleNamespace(
            get_session=lambda _: session
        ),
        "workspaces": SimpleNamespace(
            validate_workspace=lambda _: root
        ),
        "reserve": reserve,
        "release": release,
    }

    return SimpleNamespace(
        root=root,
        session=session,
        reserved=reserved,
        access=access,
    )


def inspect(ready):
    return inspect_build_configuration(
        BUILD_ID,
        **ready.access,
    )


def preview(ready, changes, catalog=None):
    if catalog is None:
        catalog = inspect(ready)

    return preview_build_configuration(
        BUILD_ID,
        changes,
        expected_sha256=catalog["sha256"],
        expected_rules_sha256=catalog["rules_sha256"],
        **ready.access,
    )


def test_read_configuration(ready):
    assert read_workspace_configuration(
        ready.root
    ) == (HEADER, SCRIPT)


def test_inspect_build(ready):
    result = inspect(ready)
    assert result["build_id"] == BUILD_ID
    assert result["editable_count"] == 2


def test_read_only(ready):
    result = inspect(ready)
    assert result["write_supported"] is False
    assert result["workspace_modified"] is False


def test_preview(ready):
    result = preview(ready, {"WITH_DEBUG": True})
    assert result["changed_count"] == 1
    assert "#define WITH_DEBUG 1" in result["content"]


def test_preview_preserves_files(ready):
    preview(ready, {"WITH_DEBUG": True})

    assert (ready.root / "config.h").read_text() == HEADER
    assert (ready.root / "config.sh").read_text() == SCRIPT


def test_reservation_released(ready):
    inspect(ready)
    assert not ready.reserved


def test_reservation_released_on_error(ready):
    (ready.root / "config.h").unlink()

    with pytest.raises(FileNotFoundError):
        inspect(ready)

    assert not ready.reserved


def test_busy_session(ready):
    ready.reserved.add(BUILD_ID)

    with pytest.raises(PatchBuildAccessError):
        inspect(ready)


def test_workspace_lock(ready):
    with lock_workspace(ready.root):
        with pytest.raises(WorkspaceBusyError):
            inspect(ready)

    assert not ready.reserved


@pytest.mark.parametrize("status", [
    "completed",
    "failed",
    "interrupted",
])
def test_inactive_session(ready, status):
    ready.session["status"] = status

    with pytest.raises(PatchBuildAccessError):
        inspect(ready)


def test_unprepared_session(ready):
    ready.session["workspace_path"] = None

    with pytest.raises(PatchBuildAccessError):
        inspect(ready)


@pytest.mark.parametrize("build_id", [
    "../workspace",
    "",
    "A" * 32,
])
def test_invalid_build_id(ready, build_id):
    with pytest.raises(PatchBuildAccessError):
        inspect_build_configuration(
            build_id,
            **ready.access,
        )


@pytest.mark.parametrize("name", [
    "config.h",
    "config.sh",
])
def test_symlink_rejected(ready, tmp_path, name):
    target = tmp_path / "outside"
    target.write_text("external content")

    path = ready.root / name
    path.unlink()
    path.symlink_to(target)

    with pytest.raises(OSError):
        inspect(ready)


def test_workspace_symlink(ready, tmp_path):
    link = tmp_path / "linked"
    link.symlink_to(ready.root, target_is_directory=True)

    with pytest.raises(OSError):
        read_workspace_configuration(link)


def test_hardlink_rejected(ready, tmp_path):
    os.link(
        ready.root / "config.h",
        tmp_path / "linked-header",
    )

    with pytest.raises(ConfigEditorError):
        inspect(ready)


def test_fifo_rejected(ready):
    path = ready.root / "config.h"
    path.unlink()
    os.mkfifo(path)

    with pytest.raises(ConfigEditorError):
        inspect(ready)


def test_directory_rejected(ready):
    path = ready.root / "config.h"
    path.unlink()
    path.mkdir()

    with pytest.raises(ConfigEditorError):
        inspect(ready)


def test_size_limit(ready):
    (ready.root / "config.h").write_bytes(
        b"x" * (MAX_CONFIG_BYTES + 1)
    )

    with pytest.raises(ConfigEditorError):
        inspect(ready)


def test_invalid_utf8(ready):
    (ready.root / "config.h").write_bytes(b"\xff")

    with pytest.raises(ConfigEditorError):
        inspect(ready)


def test_nul_rejected(ready):
    (ready.root / "config.h").write_bytes(b"\x00")

    with pytest.raises(ConfigEditorError):
        inspect(ready)


def test_crlf_preserved(ready):
    data = HEADER.replace("\n", "\r\n")
    (ready.root / "config.h").write_bytes(data.encode())

    content, _ = read_workspace_configuration(ready.root)

    assert content == data


@pytest.mark.parametrize("name", [
    "../config.h",
    "/etc/passwd",
    "Makefile",
])
def test_filename_allowlist(ready, name):
    with open_config_directory(ready.root) as fd:
        with pytest.raises(ConfigEditorError):
            read_config_file(fd, name)


def test_stale_header(ready):
    catalog = inspect(ready)

    (ready.root / "config.h").write_text(
        HEADER + "\n"
    )

    with pytest.raises(ConfigEditorError):
        preview(ready, {}, catalog)


def test_stale_script(ready):
    catalog = inspect(ready)

    (ready.root / "config.sh").write_text(
        SCRIPT + "\n"
    )

    with pytest.raises(ConfigEditorError):
        preview(ready, {}, catalog)


def test_script_never_executed(ready):
    marker = ready.root / "executed"

    (ready.root / "config.sh").write_text(
        SCRIPT + '\ntouch executed\n'
    )

    inspect(ready)
    preview(ready, {"WITH_DEBUG": True})

    assert not marker.exists()
