import hashlib
import os
from pathlib import Path

import pytest

from installer import download_storage as module
from installer.download_storage import (
    DownloadStorageError,
    store_download,
)
from installer.github_release import (
    ARCHIVE_NAME,
    MANIFEST_NAME,
    METADATA_NAME,
)


CONTENT = b"verified download"
DIGEST = hashlib.sha256(CONTENT).hexdigest()


@pytest.fixture
def storage(tmp_path):
    root = tmp_path / "downloads"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    return root


def save(root, chunks=None, **kwargs):
    options = {
        "expected_size": len(CONTENT),
        "expected_sha256": DIGEST,
    }

    options.update(kwargs)

    return store_download(
        root,
        ARCHIVE_NAME,
        [CONTENT] if chunks is None else chunks,
        **options,
    )


def test_verified_download(storage):
    result = save(storage)

    assert result.path == storage / ARCHIVE_NAME
    assert result.path.read_bytes() == CONTENT
    assert result.size == len(CONTENT)
    assert result.sha256 == DIGEST
    assert result.checksum_verified is True


def test_streaming_chunks(storage):
    result = save(
        storage,
        (CONTENT[i:i + 2]
         for i in range(0, len(CONTENT), 2)),
    )

    assert result.path.read_bytes() == CONTENT


def test_private_permissions(storage):
    result = save(storage)

    assert result.path.stat().st_mode & 0o777 == 0o600


def test_no_partial_file_after_success(storage):
    save(storage)

    assert list(storage.iterdir()) == [
        storage / ARCHIVE_NAME
    ]


def test_checksum_not_supplied(storage):
    result = save(
        storage,
        expected_sha256=None,
    )

    assert result.sha256 == DIGEST
    assert result.checksum_verified is False


def test_uppercase_checksum(storage):
    result = save(
        storage,
        expected_sha256=DIGEST.upper(),
    )

    assert result.checksum_verified is True


def test_progress(storage):
    events = []

    save(
        storage,
        [CONTENT[:4], CONTENT[4:]],
        progress=lambda done, total: events.append(
            (done, total)
        ),
    )

    assert events == [
        (0, len(CONTENT)),
        (4, len(CONTENT)),
        (len(CONTENT), len(CONTENT)),
    ]


def test_not_published_during_streaming(storage):
    def chunks():
        yield CONTENT[:4]

        assert not (
            storage / ARCHIVE_NAME
        ).exists()

        assert len(list(storage.glob("*.part"))) == 1

        yield CONTENT[4:]

    save(storage, chunks())


def test_existing_file_preserved(storage):
    target = storage / ARCHIVE_NAME
    target.write_bytes(b"existing")

    with pytest.raises(DownloadStorageError):
        save(storage)

    assert target.read_bytes() == b"existing"
    assert list(storage.iterdir()) == [target]


def test_existing_directory_preserved(storage):
    target = storage / ARCHIVE_NAME
    target.mkdir()

    with pytest.raises(DownloadStorageError):
        save(storage)

    assert target.is_dir()


def test_existing_symlink_preserved(storage, tmp_path):
    external = tmp_path / "external"
    external.write_bytes(b"original")

    target = storage / ARCHIVE_NAME
    target.symlink_to(external)

    with pytest.raises(DownloadStorageError):
        save(storage)

    assert target.is_symlink()
    assert external.read_bytes() == b"original"


def test_dangling_symlink_rejected(storage, tmp_path):
    target = storage / ARCHIVE_NAME
    target.symlink_to(tmp_path / "missing")

    with pytest.raises(DownloadStorageError):
        save(storage)

    assert target.is_symlink()


def test_concurrent_destination_preserved(storage):
    target = storage / ARCHIVE_NAME

    def chunks():
        yield CONTENT[:4]

        target.write_bytes(b"concurrent file")

        yield CONTENT[4:]

    with pytest.raises(DownloadStorageError):
        save(storage, chunks())

    assert target.read_bytes() == b"concurrent file"
    assert list(storage.iterdir()) == [target]


def test_checksum_failure_cleanup(storage):
    with pytest.raises(DownloadStorageError):
        save(storage, expected_sha256="0" * 64)

    assert list(storage.iterdir()) == []


@pytest.mark.parametrize(
    "chunks",
    [
        [],
        [b"short"],
        [CONTENT + b"extra"],
        [b""],
        ["invalid"],
        [bytearray(CONTENT)],
        [None],
    ],
)
def test_invalid_stream_cleanup(storage, chunks):
    with pytest.raises(DownloadStorageError):
        save(storage, chunks)

    assert list(storage.iterdir()) == []


def test_chunk_size_limit(storage, monkeypatch):
    monkeypatch.setattr(module, "MAX_CHUNK_BYTES", 2)

    with pytest.raises(DownloadStorageError):
        save(storage)

    assert list(storage.iterdir()) == []


def test_interrupted_stream_cleanup(storage):
    def chunks():
        yield CONTENT[:4]
        raise OSError("Simulated network interruption")

    with pytest.raises(DownloadStorageError):
        save(storage, chunks())

    assert list(storage.iterdir()) == []


def test_keyboard_interrupt_cleanup(storage):
    def chunks():
        yield CONTENT[:4]
        raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        save(storage, chunks())

    assert list(storage.iterdir()) == []


def test_progress_failure_cleanup(storage):
    def progress(done, total):
        if done:
            raise RuntimeError("Simulated callback failure")

    with pytest.raises(RuntimeError):
        save(storage, progress=progress)

    assert list(storage.iterdir()) == []


@pytest.mark.parametrize(
    "mode",
    [0o755, 0o777, 0o750],
)
def test_unsafe_directory_permissions(storage, mode):
    storage.chmod(mode)

    with pytest.raises(DownloadStorageError):
        save(storage)

    assert list(storage.iterdir()) == []


def test_symlink_directory_rejected(storage, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(storage)

    with pytest.raises(DownloadStorageError):
        save(alias)

    assert list(storage.iterdir()) == []


def test_symlink_parent_rejected(storage, tmp_path):
    child = storage / "child"
    child.mkdir(mode=0o700)

    alias = tmp_path / "alias"
    alias.symlink_to(storage)

    with pytest.raises(DownloadStorageError):
        save(alias / "child")

    assert list(child.iterdir()) == []


def test_relative_directory_rejected():
    with pytest.raises(DownloadStorageError):
        save(Path("downloads"))


def test_missing_directory_rejected(tmp_path):
    target = tmp_path / "missing"

    with pytest.raises(DownloadStorageError):
        save(target)

    assert not target.exists()


@pytest.mark.parametrize(
    "name",
    [
        "../outside",
        "/absolute",
        ".env",
        "unknown.zip",
        "",
        None,
    ],
)
def test_invalid_filename(storage, name):
    with pytest.raises(DownloadStorageError):
        store_download(
            storage,
            name,
            [CONTENT],
            expected_size=len(CONTENT),
        )

    assert list(storage.iterdir()) == []


@pytest.mark.parametrize(
    "size",
    [0, -1, True, "10", 1024 ** 3],
)
def test_invalid_expected_size(storage, size):
    with pytest.raises(DownloadStorageError):
        save(storage, expected_size=size)

    assert list(storage.iterdir()) == []


def test_invalid_expected_checksum(storage):
    with pytest.raises(DownloadStorageError):
        save(storage, expected_sha256="invalid")

    assert list(storage.iterdir()) == []


def test_invalid_progress(storage):
    with pytest.raises(DownloadStorageError):
        save(storage, progress="invalid")

    assert list(storage.iterdir()) == []


@pytest.mark.parametrize(
    "name",
    [ARCHIVE_NAME, MANIFEST_NAME, METADATA_NAME],
)
def test_supported_asset_names(storage, name):
    result = store_download(
        storage,
        name,
        [CONTENT],
        expected_size=len(CONTENT),
        expected_sha256=DIGEST,
    )

    assert result.path.name == name


def test_disk_verification_failure(storage, monkeypatch):
    def fail(*args):
        raise DownloadStorageError(
            "Simulated disk integrity failure"
        )

    monkeypatch.setattr(
        module, "_verify_saved_file", fail
    )

    with pytest.raises(DownloadStorageError):
        save(storage)

    assert list(storage.iterdir()) == []


def test_publication_failure(storage, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("Simulated publication failure")

    monkeypatch.setattr(module.os, "link", fail)

    with pytest.raises(DownloadStorageError):
        save(storage)

    assert list(storage.iterdir()) == []


def test_post_publication_verification_failure(
    storage, monkeypatch
):
    original = module._verify_saved_file

    def verify(directory, name, size, digest):
        if name == ARCHIVE_NAME:
            raise DownloadStorageError(
                "Simulated final verification failure"
            )

        return original(
            directory, name, size, digest
        )

    monkeypatch.setattr(
        module, "_verify_saved_file", verify
    )

    with pytest.raises(DownloadStorageError):
        save(storage)

    assert list(storage.iterdir()) == []


def test_directory_sync_failure(storage, monkeypatch):
    original = os.fsync
    failed = False

    def sync(fd):
        nonlocal failed

        import stat

        if (
            stat.S_ISDIR(os.fstat(fd).st_mode)
            and not failed
        ):
            failed = True
            raise OSError("Simulated directory sync failure")

        return original(fd)

    monkeypatch.setattr(module.os, "fsync", sync)

    with pytest.raises(DownloadStorageError):
        save(storage)

    assert list(storage.iterdir()) == []
