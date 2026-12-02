import uuid

import pytest

from app.services.build_engine.workspace import (
    BuildWorkspaceError,
    prepare_build_workspace,
)


def build_id():
    return uuid.uuid4().hex


def test_workspace_copies_source_without_modifying_it(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:\\n\\t@true\\n")
    (source / "oscam.c").write_text("original")

    workspace = prepare_build_workspace(
        build_id(), source, workspace_dir=tmp_path / "workspaces"
    )

    assert (workspace / "oscam.c").read_text() == "original"
    (workspace / "oscam.c").write_text("modified")
    assert (source / "oscam.c").read_text() == "original"


def test_existing_workspace_is_not_overwritten(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:")

    identifier = build_id()
    root = tmp_path / "workspaces"
    target = root / identifier
    target.mkdir(parents=True)
    (target / "keep.txt").write_text("untouched")

    with pytest.raises(BuildWorkspaceError):
        prepare_build_workspace(
            identifier, source, workspace_dir=root
        )

    assert (target / "keep.txt").read_text() == "untouched"


def test_source_symlink_is_rejected(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:")
    (source / "outside").symlink_to(tmp_path)

    with pytest.raises(BuildWorkspaceError, match="Symlink"):
        prepare_build_workspace(
            build_id(), source, workspace_dir=tmp_path / "workspaces"
        )


def test_git_metadata_is_excluded(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:")
    (source / ".git").mkdir()
    (source / ".git" / "config").write_text("private")

    workspace = prepare_build_workspace(
        build_id(), source, workspace_dir=tmp_path / "workspaces"
    )

    assert (workspace / "Makefile").exists()
    assert not (workspace / ".git").exists()


def test_invalid_build_id_is_rejected(tmp_path):
    with pytest.raises(BuildWorkspaceError, match="Build-ID"):
        prepare_build_workspace(
            "../escape", tmp_path, workspace_dir=tmp_path / "workspaces"
        )


def test_workspace_inside_source_is_rejected(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:")

    with pytest.raises(BuildWorkspaceError, match="innerhalb"):
        prepare_build_workspace(
            build_id(), source, workspace_dir=source / "workspaces"
        )



def test_concurrent_destination_is_not_overwritten(
    tmp_path, monkeypatch
):
    from app.services.build_engine import workspace as module

    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:")

    root = tmp_path / "workspaces"
    identifier = build_id()
    original_publish = module.publish_checkout_exclusive

    def competing_publish(staging, destination):
        destination.mkdir()
        (destination / "keep.txt").write_text("untouched")
        return original_publish(staging, destination)

    monkeypatch.setattr(
        module, "publish_checkout_exclusive", competing_publish
    )

    with pytest.raises(BuildWorkspaceError):
        prepare_build_workspace(identifier, source, workspace_dir=root)

    assert (root / identifier / "keep.txt").read_text() == "untouched"
    assert not list(root.glob(f".{identifier}.*.tmp"))


def test_publication_failure_cleans_staging(tmp_path, monkeypatch):
    from app.services.build_engine import workspace as module
    from app.services.source_manager.checkout import SourceCheckoutError

    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:")

    root = tmp_path / "workspaces"
    identifier = build_id()

    def reject_publish(staging, destination):
        raise SourceCheckoutError("Publication rejected")

    monkeypatch.setattr(
        module, "publish_checkout_exclusive", reject_publish
    )

    with pytest.raises(BuildWorkspaceError, match="Publication rejected"):
        prepare_build_workspace(identifier, source, workspace_dir=root)

    assert not (root / identifier).exists()
    assert not list(root.glob(f".{identifier}.*.tmp"))



def test_safe_copy_rejects_replaced_file_symlink(tmp_path, monkeypatch):
    import os
    from app.services.build_engine import workspace as module

    source = tmp_path / "source"
    source.mkdir()
    victim = source / "oscam.c"
    victim.write_text("safe")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")

    original_open = os.open
    replaced = False

    def racing_open(path, flags, *args, **kwargs):
        nonlocal replaced
        if path == "oscam.c" and not replaced:
            replaced = True
            victim.unlink()
            victim.symlink_to(outside)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(module.os, "open", racing_open)

    with pytest.raises(OSError):
        module._copy_source_safely(source, tmp_path / "copy")

    assert outside.read_text() == "secret"


def test_safe_copy_rejects_replaced_directory_symlink(tmp_path, monkeypatch):
    import os
    from app.services.build_engine import workspace as module

    source = tmp_path / "source"
    child = source / "src"
    child.mkdir(parents=True)
    (child / "oscam.c").write_text("safe")

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")

    original_open = os.open
    replaced = False

    def racing_open(path, flags, *args, **kwargs):
        nonlocal replaced
        if path == "src" and not replaced:
            replaced = True
            (child / "oscam.c").unlink()
            child.rmdir()
            child.symlink_to(outside, target_is_directory=True)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(module.os, "open", racing_open)

    with pytest.raises(OSError):
        module._copy_source_safely(source, tmp_path / "copy")

    assert (outside / "secret.txt").read_text() == "secret"


def test_safe_copy_rejects_special_file(tmp_path):
    import os
    from app.services.build_engine.workspace import _copy_source_safely

    source = tmp_path / "source"
    source.mkdir()
    os.mkfifo(source / "pipe")

    with pytest.raises(BuildWorkspaceError, match="Spezialdatei"):
        _copy_source_safely(source, tmp_path / "copy")



def test_modified_source_during_copy_is_rejected(tmp_path, monkeypatch):
    import shutil
    from app.services.build_engine import workspace as module

    source = tmp_path / "source"
    source.mkdir()
    (source / "Makefile").write_text("all:")
    source_file = source / "oscam.c"
    source_file.write_text("original")

    original_copy = shutil.copyfileobj

    def modify_during_copy(reader, writer, *args, **kwargs):
        original_copy(reader, writer, *args, **kwargs)
        source_file.write_text("changed during copying")

    monkeypatch.setattr(
        module.shutil,
        "copyfileobj",
        modify_during_copy,
    )

    identifier = build_id()
    root = tmp_path / "workspaces"

    with pytest.raises(BuildWorkspaceError, match="verändert"):
        prepare_build_workspace(
            identifier,
            source,
            workspace_dir=root,
        )

    assert not (root / identifier).exists()
    assert not list(root.glob(f".{identifier}.*.tmp"))



def test_safe_copy_preserves_executable_bits(tmp_path):
    import stat

    source = tmp_path / "source"
    source.mkdir()

    script = source / "build.sh"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)

    regular = source / "Makefile"
    regular.write_text("all:\n", encoding="utf-8")
    regular.chmod(0o644)

    identifier = build_id()
    workspace = prepare_build_workspace(
        identifier,
        source,
        workspace_dir=tmp_path / "workspaces",
    )

    script_mode = (workspace / "build.sh").stat().st_mode
    regular_mode = (workspace / "Makefile").stat().st_mode

    assert script_mode & stat.S_IXUSR
    assert script_mode & stat.S_IXGRP
    assert script_mode & stat.S_IXOTH
    assert not regular_mode & 0o111
    assert not script_mode & (stat.S_ISUID | stat.S_ISGID)
