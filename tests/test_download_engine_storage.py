import hashlib

import pytest

from app.services.download_engine.storage import (
    DownloadStorageError,
    store_verified_stream,
)

from app.services.download_engine.streaming import (
    StreamIntegrityError,
)


DATA = b"synthetic toolchain archive"
NAME = "toolchain.tar.xz"
SHA = hashlib.sha256(DATA).hexdigest()


def store(directory, chunks=None, **options):
    settings = {
        "expected_size": len(DATA),
        "expected_sha256": SHA,
    }

    settings.update(options)

    return store_verified_stream(
        directory,
        NAME,
        [DATA] if chunks is None else chunks,
        **settings,
    )


def test_successful_storage(tmp_path):
    result = store(tmp_path)

    assert result.path == tmp_path / NAME
    assert result.path.read_bytes() == DATA
    assert result.size_bytes == len(DATA)
    assert result.sha256 == SHA
    assert result.chunks_written == 1
    assert list(tmp_path.iterdir()) == [result.path]


def test_multiple_chunks(tmp_path):
    result = store(
        tmp_path,
        [DATA[:5], DATA[5:]],
    )

    assert result.chunks_written == 2
    assert result.path.read_bytes() == DATA


def test_checksum_failure_cleanup(tmp_path):
    with pytest.raises(StreamIntegrityError):
        store(
            tmp_path,
            expected_sha256="0" * 64,
        )

    assert list(tmp_path.iterdir()) == []


def test_truncated_download_cleanup(tmp_path):
    with pytest.raises(StreamIntegrityError):
        store(tmp_path, [DATA[:-1]])

    assert list(tmp_path.iterdir()) == []


def test_oversized_download_cleanup(tmp_path):
    with pytest.raises(StreamIntegrityError):
        store(tmp_path, [DATA, b"x"])

    assert list(tmp_path.iterdir()) == []


def test_interrupted_download_cleanup(tmp_path):
    def chunks():
        yield DATA[:5]
        raise OSError("Simulated connection failure")

    with pytest.raises(DownloadStorageError):
        store(tmp_path, chunks())

    assert list(tmp_path.iterdir()) == []


def test_existing_archive_preserved(tmp_path):
    target = tmp_path / NAME
    target.write_bytes(b"original")

    with pytest.raises(DownloadStorageError):
        store(tmp_path)

    assert target.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [target]


def test_existing_directory_rejected(tmp_path):
    target = tmp_path / NAME
    target.mkdir()

    with pytest.raises(DownloadStorageError):
        store(tmp_path)

    assert target.is_dir()


def test_destination_symlink_rejected(tmp_path):
    original = tmp_path / "original"
    original.write_bytes(b"original")

    target = tmp_path / NAME
    target.symlink_to(original)

    with pytest.raises(DownloadStorageError):
        store(tmp_path)

    assert original.read_bytes() == b"original"
    assert target.is_symlink()


def test_dangling_symlink_rejected(tmp_path):
    target = tmp_path / NAME
    target.symlink_to(tmp_path / "missing")

    with pytest.raises(DownloadStorageError):
        store(tmp_path)

    assert target.is_symlink()
    assert not (tmp_path / "missing").exists()


def test_symlink_directory_rejected(tmp_path):
    real = tmp_path / "real"
    real.mkdir()

    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)

    with pytest.raises(DownloadStorageError):
        store(alias)

    assert list(real.iterdir()) == []


def test_symlink_parent_rejected(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    child = real / "child"
    child.mkdir()

    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)

    with pytest.raises(DownloadStorageError):
        store(alias / "child")

    assert list(child.iterdir()) == []


def test_missing_directory_rejected(tmp_path):
    missing = tmp_path / "missing"

    with pytest.raises(DownloadStorageError):
        store(missing)

    assert not missing.exists()


def test_concurrent_destination_preserved(tmp_path):
    target = tmp_path / NAME

    def chunks():
        yield DATA
        target.write_bytes(b"other download")

    with pytest.raises(DownloadStorageError):
        store(tmp_path, chunks())

    assert target.read_bytes() == b"other download"
    assert list(tmp_path.iterdir()) == [target]


def test_not_published_before_verification(tmp_path):
    def chunks():
        yield DATA[:5]
        assert not (tmp_path / NAME).exists()
        yield DATA[5:]
        assert not (tmp_path / NAME).exists()

    result = store(tmp_path, chunks())

    assert result.path.read_bytes() == DATA


@pytest.mark.parametrize("filename", [
    "",
    ".",
    "..",
    "../archive.tar.xz",
    "/archive.tar.xz",
    "sub/archive.tar.xz",
    "sub\\archive.tar.xz",
    "archive..tar.xz",
    "archive name.tar.xz",
    "archive\n.tar.xz",
    "archive\x00.tar.xz",
    "a" * 241,
    None,
    123,
])
def test_invalid_filename(tmp_path, filename):
    with pytest.raises(DownloadStorageError):
        store_verified_stream(
            tmp_path,
            filename,
            [DATA],
            expected_size=len(DATA),
            expected_sha256=SHA,
        )

    assert list(tmp_path.iterdir()) == []
