"""Offline tests for backup-protected toolchain updates."""

from dataclasses import replace

import pytest

from app.services.toolchain_manager import update_executor as executor
from app.services.toolchain_manager.download_catalog import ToolchainDownload
from app.services.toolchain_manager.installation_metadata import (
    create_metadata,
    write_metadata,
    read_metadata,
    METADATA_FILENAME,
)
from app.services.toolchain_manager.update_guard import (
    create_update_approval,
    UpdateApprovalError,
)
from app.services.toolchain_manager.backup_manifest import (
    verify_backup_integrity,
)
from app.services.toolchain_manager.backup_integrity import (
    snapshot_tree,
    snapshot_digest,
)
from app.services.toolchain_manager.operation_scope import (
    operation_active,
)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    root = tmp_path / "toolchains"
    target = root / "test_toolchain"
    target.mkdir(parents=True)

    backup_root = tmp_path / "backups"

    old = ToolchainDownload(
        toolchain_id="test_toolchain",
        version="1.0.0",
        provider="speedy005",
        url="https://github.com/test/old.tar.xz",
        filename="old.tar.xz",
        sha256="a" * 64,
        size_bytes=100,
    )

    new = replace(
        old,
        version="2.0.0",
        url="https://github.com/test/new.tar.xz",
        filename="new.tar.xz",
        sha256="b" * 64,
        size_bytes=200,
    )

    (target / "compiler").write_text("old compiler")
    write_metadata(target, create_metadata(old))

    approval = create_update_approval(root, new)
    original_digest = snapshot_digest(snapshot_tree(target))

    monkeypatch.setattr(executor.installer, "TOOLCHAIN_DIR", root)
    monkeypatch.setattr(
        executor,
        "load_download_catalog",
        lambda: (new,),
    )

    calls = []

    def fake_install(toolchain_id, **kwargs):
        assert operation_active(root)
        assert kwargs["expected_entry"] == new
        calls.append(toolchain_id)

        (target / "compiler").write_text("new compiler")
        (target / METADATA_FILENAME).unlink()
        write_metadata(target, create_metadata(new))

        return {"installed": True}

    monkeypatch.setattr(
        executor.installer,
        "install_toolchain",
        fake_install,
    )

    return {
        "root": root,
        "target": target,
        "backups": backup_root,
        "old": old,
        "new": new,
        "approval": approval,
        "digest": original_digest,
        "calls": calls,
    }


def run_update(env, **kwargs):
    options = {"confirmed": True}
    options.update(kwargs)

    return executor.execute_toolchain_update(
        "test_toolchain",
        env["approval"],
        env["backups"],
        **options,
    )


def test_successful_update(environment):
    env = environment
    result = run_update(env)

    assert result["updated"] is True
    assert result["backup_verified"] is True
    assert result["installation_verified"] is True
    assert result["previous_version"] == "1.0.0"
    assert result["new_version"] == "2.0.0"
    assert env["calls"] == ["test_toolchain"]

    assert verify_backup_integrity(
        env["backups"], result["backup_id"]
    )["tree_sha256"] == env["digest"]

    assert read_metadata(env["target"]).version == "2.0.0"


def test_confirmation_required(environment):
    env = environment

    with pytest.raises(executor.ToolchainUpdateError):
        run_update(env, confirmed=False)

    assert not env["calls"]
    assert not env["backups"].exists()


def test_native_protected(environment):
    env = environment

    with pytest.raises(executor.ToolchainUpdateError):
        executor.execute_toolchain_update(
            "native",
            env["approval"],
            env["backups"],
            confirmed=True,
        )

    assert not env["calls"]


def test_download_limit(environment):
    env = environment

    with pytest.raises(executor.ToolchainUpdateError):
        run_update(env, max_download_bytes=100)

    assert not env["calls"]
    assert not env["backups"].exists()


def test_stale_approval(environment, monkeypatch):
    env = environment

    changed = replace(env["new"], version="3.0.0")

    monkeypatch.setattr(
        executor,
        "load_download_catalog",
        lambda: (changed,),
    )

    with pytest.raises(UpdateApprovalError):
        run_update(env)

    assert not env["calls"]
    assert not env["backups"].exists()


def test_backup_failure_prevents_update(environment, monkeypatch):
    env = environment

    def fail(*args, **kwargs):
        raise OSError("Simulated backup failure")

    monkeypatch.setattr(
        executor, "create_toolchain_backup", fail
    )

    with pytest.raises(OSError):
        run_update(env)

    assert not env["calls"]


def test_failed_installation_preserves_original(
    environment, monkeypatch
):
    env = environment

    def fail(*args, **kwargs):
        raise RuntimeError("Simulated download failure")

    monkeypatch.setattr(
        executor.installer, "install_toolchain", fail
    )

    with pytest.raises(
        executor.ToolchainUpdateError,
        match="Previous installation unchanged",
    ):
        run_update(env)

    assert snapshot_digest(
        snapshot_tree(env["target"])
    ) == env["digest"]

    assert env["backups"].is_dir()
    assert not operation_active(env["root"])


def test_wrong_metadata_triggers_rollback(
    environment, monkeypatch
):
    env = environment

    def wrong_install(*args, **kwargs):
        (env["target"] / "compiler").write_text("wrong compiler")
        return {"installed": True}

    monkeypatch.setattr(
        executor.installer,
        "install_toolchain",
        wrong_install,
    )

    with pytest.raises(
        executor.ToolchainUpdateError,
        match="Previous installation restored",
    ):
        run_update(env)

    assert snapshot_digest(
        snapshot_tree(env["target"])
    ) == env["digest"]

    assert read_metadata(env["target"]).version == "1.0.0"


def test_missing_metadata_triggers_rollback(
    environment, monkeypatch
):
    env = environment

    def broken_install(*args, **kwargs):
        (env["target"] / METADATA_FILENAME).unlink()
        return {"installed": True}

    monkeypatch.setattr(
        executor.installer,
        "install_toolchain",
        broken_install,
    )

    with pytest.raises(
        executor.ToolchainUpdateError,
        match="Previous installation restored",
    ):
        run_update(env)

    assert snapshot_digest(
        snapshot_tree(env["target"])
    ) == env["digest"]


def test_lock_released_after_success(environment):
    env = environment
    run_update(env)

    assert not operation_active(env["root"])
