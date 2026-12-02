import os
import socket
import subprocess

from dataclasses import replace

import pytest

from app.services.toolchain_manager.download_catalog import (
    ToolchainDownload,
)
from app.services.toolchain_manager.installation_metadata import (
    METADATA_FILENAME,
    create_metadata,
    write_metadata,
)
from app.services.toolchain_manager.update_guard import (
    UpdateApprovalError,
    create_update_approval,
    validate_update_approval,
    validate_batch_approvals,
)


ENTRY = ToolchainDownload(
    toolchain_id="test_toolchain",
    version="2.0",
    provider="speedy005",
    url="https://github.com/test/archive.tar.xz",
    filename="archive.tar.xz",
    sha256="a" * 64,
    size_bytes=123,
)


@pytest.fixture(autouse=True)
def block_external_operations(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("External operation forbidden.")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)


def prepare(root, entry=ENTRY, version="1.0"):
    target = root / entry.toolchain_id
    target.mkdir()

    metadata = create_metadata(
        replace(entry, version=version)
    )

    write_metadata(target, metadata)

    return target


def test_valid_approval(tmp_path):
    prepare(tmp_path)

    approval = create_update_approval(tmp_path, ENTRY)

    assert len(approval.fingerprint) == 64

    assert validate_update_approval(
        tmp_path, ENTRY, approval
    ) == approval


@pytest.mark.parametrize("changes", [
    {"version": "3.0"},
    {"sha256": "b" * 64},
    {"size_bytes": 456},
    {"url": "https://github.com/other/archive.tar.xz"},
    {"filename": "different.tar.xz"},
    {"provider": "other"},
])
def test_changed_download(tmp_path, changes):
    prepare(tmp_path)

    approval = create_update_approval(tmp_path, ENTRY)

    with pytest.raises(UpdateApprovalError):
        validate_update_approval(
            tmp_path,
            replace(ENTRY, **changes),
            approval,
        )


def test_changed_installation(tmp_path):
    target = prepare(tmp_path)

    approval = create_update_approval(tmp_path, ENTRY)

    (target / METADATA_FILENAME).unlink()

    write_metadata(
        target,
        create_metadata(replace(ENTRY, version="1.5")),
    )

    with pytest.raises(UpdateApprovalError):
        validate_update_approval(
            tmp_path, ENTRY, approval
        )


@pytest.mark.parametrize("version", [
    "2.0",
    "3.0",
    "unknown",
    "1.0-beta",
])
def test_non_update_blocked(tmp_path, version):
    prepare(tmp_path, version=version)

    with pytest.raises(UpdateApprovalError):
        create_update_approval(tmp_path, ENTRY)


def test_missing_installation(tmp_path):
    with pytest.raises(UpdateApprovalError):
        create_update_approval(tmp_path, ENTRY)


def test_unknown_installation(tmp_path):
    (tmp_path / ENTRY.toolchain_id).mkdir()

    with pytest.raises(UpdateApprovalError):
        create_update_approval(tmp_path, ENTRY)


def test_corrupt_metadata(tmp_path):
    target = prepare(tmp_path)

    (target / METADATA_FILENAME).write_text("broken")

    with pytest.raises(UpdateApprovalError):
        create_update_approval(tmp_path, ENTRY)


def test_unsafe_installation(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()

    (tmp_path / ENTRY.toolchain_id).symlink_to(outside)

    with pytest.raises(UpdateApprovalError):
        create_update_approval(tmp_path, ENTRY)


def test_modified_approval(tmp_path):
    prepare(tmp_path)

    approval = create_update_approval(tmp_path, ENTRY)

    with pytest.raises(UpdateApprovalError):
        validate_update_approval(
            tmp_path,
            ENTRY,
            replace(approval, fingerprint="0" * 64),
        )


def test_wrong_toolchain(tmp_path):
    prepare(tmp_path)

    approval = create_update_approval(tmp_path, ENTRY)

    with pytest.raises(UpdateApprovalError):
        validate_update_approval(
            tmp_path,
            ENTRY,
            replace(approval, toolchain_id="other"),
        )


def test_batch(tmp_path):
    second = replace(ENTRY, toolchain_id="second")

    prepare(tmp_path)
    prepare(tmp_path, second)

    first_approval = create_update_approval(tmp_path, ENTRY)
    second_approval = create_update_approval(tmp_path, second)

    approvals = (first_approval, second_approval)

    assert validate_batch_approvals(
        tmp_path,
        [ENTRY, second],
        approvals,
    ) == approvals


def test_duplicate_approval(tmp_path):
    prepare(tmp_path)

    approval = create_update_approval(tmp_path, ENTRY)

    with pytest.raises(UpdateApprovalError):
        validate_batch_approvals(
            tmp_path,
            [ENTRY],
            [approval, approval],
        )


def test_duplicate_catalog(tmp_path):
    with pytest.raises(UpdateApprovalError):
        validate_batch_approvals(
            tmp_path, [ENTRY, ENTRY], []
        )


def test_removed_download(tmp_path):
    prepare(tmp_path)

    approval = create_update_approval(tmp_path, ENTRY)

    with pytest.raises(UpdateApprovalError):
        validate_batch_approvals(
            tmp_path, [], [approval]
        )


def test_empty_batch(tmp_path):
    assert validate_batch_approvals(
        tmp_path, [], []
    ) == ()


def test_preview_read_only(tmp_path):
    target = prepare(tmp_path)

    before = (target / METADATA_FILENAME).read_bytes()

    approval = create_update_approval(tmp_path, ENTRY)

    validate_update_approval(
        tmp_path, ENTRY, approval
    )

    assert (target / METADATA_FILENAME).read_bytes() == before

    assert len(list(target.iterdir())) == 1
