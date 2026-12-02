"""Offline tests for atomic patch storage."""

import hashlib
import os

import pytest

from app.services.patch_manager.download_transport import (
    DownloadResult,
)

from app.services.patch_manager.download_storage import (
    PatchStorageError,
    store_downloaded_patch,
)


PATCH = (
    b"--- a/file.txt\n"
    b"+++ b/file.txt\n"
    b"@@ -1 +1 @@\n"
    b"-old\n"
    b"+new\n"
)


def result(data=PATCH, checksum=None):
    return DownloadResult(
        original_url="https://example.org/test.patch",
        final_url="https://example.org/test.patch",
        data=data,
        sha256=(
            hashlib.sha256(data).hexdigest()
            if checksum is None
            else checksum
        ),
        redirect_count=0,
    )


def test_store_new_patch(tmp_path):
    stored = store_downloaded_patch(
        tmp_path, "test.patch", result()
    )

    assert stored.path.read_bytes() == PATCH
    assert stored.name == "test.patch"
    assert stored.size_bytes == len(PATCH)
    assert stored.sha256 == result().sha256
    assert stored.replaced is False
    assert stored.placeholder is False
    assert stored.binary_section_count == 0
    assert stored.normalization_count == 0

    assert len(list(tmp_path.iterdir())) == 1


def test_replace_existing_patch(tmp_path):
    target = tmp_path / "test.patch"
    target.write_bytes(b"previous patch")

    stored = store_downloaded_patch(
        tmp_path, "test.patch", result()
    )

    assert stored.replaced is True
    assert target.read_bytes() == PATCH


def test_empty_placeholder(tmp_path):
    stored = store_downloaded_patch(
        tmp_path, "no.patch", result(b"")
    )

    assert stored.placeholder is True
    assert stored.size_bytes == 0
    assert stored.path.read_bytes() == b""


@pytest.mark.parametrize("data", [
    b"",
    b"<html>Download failed</html>",
    b"invalid patch",
    b"\x00",
    b"\xff",
    b"@@ -1 +1 @@\n-old\n",
    b"GIT binary patch\n",
])
def test_invalid_download_preserves_old_patch(
    tmp_path, data
):
    target = tmp_path / "test.patch"
    target.write_bytes(b"previous patch")

    with pytest.raises(PatchStorageError):
        store_downloaded_patch(
            tmp_path, "test.patch", result(data)
        )

    assert target.read_bytes() == b"previous patch"
    assert len(list(tmp_path.iterdir())) == 1


def test_checksum_mismatch(tmp_path):
    with pytest.raises(
        PatchStorageError, match="checksum"
    ):
        store_downloaded_patch(
            tmp_path,
            "test.patch",
            result(checksum="0" * 64),
        )

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", [
    "../test.patch",
    "/tmp/test.patch",
    "folder/test.patch",
    "test.txt",
    "CON.patch",
    "-test.patch",
])
def test_unsafe_destination_name(tmp_path, name):
    with pytest.raises(PatchStorageError):
        store_downloaded_patch(
            tmp_path, name, result()
        )

    assert list(tmp_path.iterdir()) == []


def test_symlink_destination(tmp_path):
    original = tmp_path / "original.txt"
    original.write_bytes(b"protected")

    target = tmp_path / "test.patch"
    target.symlink_to(original)

    with pytest.raises(PatchStorageError):
        store_downloaded_patch(
            tmp_path, "test.patch", result()
        )

    assert original.read_bytes() == b"protected"
    assert target.is_symlink()


def test_hardlink_destination(tmp_path):
    original = tmp_path / "original.txt"
    original.write_bytes(b"protected")

    os.link(
        original,
        tmp_path / "test.patch",
    )

    with pytest.raises(PatchStorageError):
        store_downloaded_patch(
            tmp_path, "test.patch", result()
        )

    assert original.read_bytes() == b"protected"


def test_directory_destination(tmp_path):
    target = tmp_path / "test.patch"
    target.mkdir()

    with pytest.raises(PatchStorageError):
        store_downloaded_patch(
            tmp_path, "test.patch", result()
        )

    assert target.is_dir()


def test_symlink_storage_directory(tmp_path):
    real = tmp_path / "real"
    real.mkdir()

    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)

    with pytest.raises(PatchStorageError):
        store_downloaded_patch(
            link, "test.patch", result()
        )

    assert list(real.iterdir()) == []


def test_symlink_storage_parent(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "patches").mkdir()

    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)

    with pytest.raises(PatchStorageError):
        store_downloaded_patch(
            link / "patches",
            "test.patch",
            result(),
        )

    assert list((real / "patches").iterdir()) == []


def test_replace_failure_preserves_original(
    tmp_path, monkeypatch
):
    target = tmp_path / "test.patch"
    target.write_bytes(b"previous patch")

    def fail(*args, **kwargs):
        raise OSError("Simulated replace failure")

    monkeypatch.setattr(
        "app.services.patch_manager.download_storage.os.replace",
        fail,
    )

    with pytest.raises(PatchStorageError):
        store_downloaded_patch(
            tmp_path, "test.patch", result()
        )

    assert target.read_bytes() == b"previous patch"
    assert len(list(tmp_path.iterdir())) == 1


def test_write_sync_failure_preserves_original(
    tmp_path, monkeypatch
):
    target = tmp_path / "test.patch"
    target.write_bytes(b"previous patch")

    def fail(*args, **kwargs):
        raise OSError("Simulated sync failure")

    monkeypatch.setattr(
        "app.services.patch_manager.download_storage.os.fsync",
        fail,
    )

    with pytest.raises(PatchStorageError):
        store_downloaded_patch(
            tmp_path, "test.patch", result()
        )

    assert target.read_bytes() == b"previous patch"
    assert len(list(tmp_path.iterdir())) == 1


def test_preserve_original_legacy_patch(tmp_path):
    data = (
        b"--- a/file.txt\n"
        b"+++ b/file.txt\n"
        b"@@ -1,2 +1,2 @@\n"
        b"-old\n"
        b"+new\n"
        b"\n"
    )

    stored = store_downloaded_patch(
        tmp_path,
        "legacy.patch",
        result(data),
    )

    assert stored.normalization_count == 1
    assert stored.path.read_bytes() == data
    assert stored.sha256 == (
        hashlib.sha256(data).hexdigest()
    )


def test_missing_storage_directory(tmp_path):
    with pytest.raises(PatchStorageError):
        store_downloaded_patch(
            tmp_path / "missing",
            "test.patch",
            result(),
        )

    assert list(tmp_path.iterdir()) == []
