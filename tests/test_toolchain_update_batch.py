"""Offline tests for sequential toolchain batch updates."""

from dataclasses import replace

import pytest

from app.services.toolchain_manager import update_batch as batch
from app.services.toolchain_manager.download_catalog import ToolchainDownload
from app.services.toolchain_manager.installation_metadata import (
    create_metadata,
    write_metadata,
)
from app.services.toolchain_manager.update_guard import (
    create_update_approval,
    UpdateApprovalError,
)
from app.services.toolchain_manager.operation_scope import (
    operation_active,
)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    root = tmp_path / "toolchains"
    root.mkdir()

    backups = tmp_path / "backups"
    entries = []
    approvals = []
    calls = []
    failures = set()

    for toolchain_id in ("test_a", "test_b", "test_c"):
        target = root / toolchain_id
        target.mkdir()

        old = ToolchainDownload(
            toolchain_id=toolchain_id,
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

        (target / "compiler").write_text("test compiler")
        write_metadata(target, create_metadata(old))

        entries.append(new)
        approvals.append(
            create_update_approval(root, new)
        )

    monkeypatch.setattr(
        batch.installer, "TOOLCHAIN_DIR", root
    )

    monkeypatch.setattr(
        batch,
        "load_download_catalog",
        lambda: tuple(entries),
    )

    def fake_update(
        toolchain_id, approval, backup_root, **kwargs
    ):
        assert operation_active(root)
        assert kwargs["confirmed"] is True
        assert kwargs["max_download_bytes"] == 200

        calls.append(toolchain_id)

        if toolchain_id in failures:
            raise RuntimeError("Simulated update failure")

        return {
            "updated": True,
            "toolchain_id": toolchain_id,
        }

    monkeypatch.setattr(
        batch, "execute_toolchain_update", fake_update
    )

    return {
        "root": root,
        "backups": backups,
        "entries": entries,
        "approvals": approvals,
        "calls": calls,
        "failures": failures,
    }


def run_batch(env, **kwargs):
    options = {"confirmed": True}
    options.update(kwargs)

    return batch.execute_batch_updates(
        env["approvals"],
        env["backups"],
        **options,
    )


def test_all_updates_successful(environment):
    env = environment
    result = run_batch(env)

    assert result["successful"] is True
    assert result["total"] == 3
    assert result["updated"] == 3
    assert result["failed"] == 0
    assert result["skipped"] == 0
    assert result["planned_download_bytes"] == 600
    assert env["calls"] == ["test_a", "test_b", "test_c"]


def test_confirmation_required(environment):
    env = environment

    with pytest.raises(batch.ToolchainBatchError):
        run_batch(env, confirmed=False)

    assert not env["calls"]


def test_empty_selection(environment):
    env = environment
    env["approvals"].clear()

    with pytest.raises(batch.ToolchainBatchError):
        run_batch(env)

    assert not env["calls"]


def test_duplicate_selection(environment):
    env = environment
    env["approvals"].append(env["approvals"][0])

    with pytest.raises(UpdateApprovalError):
        run_batch(env)

    assert not env["calls"]


def test_total_download_limit(environment):
    env = environment

    with pytest.raises(batch.ToolchainBatchError):
        run_batch(env, max_total_download_bytes=599)

    assert not env["calls"]


def test_exact_download_limit(environment):
    result = run_batch(
        environment,
        max_total_download_bytes=600,
    )

    assert result["successful"] is True


def test_stale_approval_prevents_entire_batch(environment):
    env = environment

    env["entries"][2] = replace(
        env["entries"][2],
        version="3.0.0",
    )

    with pytest.raises(UpdateApprovalError):
        run_batch(env)

    assert not env["calls"]


def test_stop_after_failure(environment):
    env = environment
    env["failures"].add("test_b")

    result = run_batch(env)

    assert result["successful"] is False
    assert result["updated"] == 1
    assert result["failed"] == 1
    assert result["skipped"] == 1
    assert env["calls"] == ["test_a", "test_b"]


def test_continue_after_failure(environment):
    env = environment
    env["failures"].add("test_b")

    result = run_batch(env, stop_on_error=False)

    assert result["successful"] is False
    assert result["updated"] == 2
    assert result["failed"] == 1
    assert result["skipped"] == 0
    assert env["calls"] == ["test_a", "test_b", "test_c"]


def test_invalid_stop_option(environment):
    with pytest.raises(batch.ToolchainBatchError):
        run_batch(environment, stop_on_error=1)


def test_invalid_download_limit(environment):
    with pytest.raises(batch.ToolchainBatchError):
        run_batch(
            environment,
            max_total_download_bytes=True,
        )


def test_lock_released_after_success(environment):
    env = environment
    run_batch(env)

    assert not operation_active(env["root"])


def test_lock_released_after_failure(environment):
    env = environment
    env["failures"].add("test_a")

    run_batch(env)

    assert not operation_active(env["root"])
