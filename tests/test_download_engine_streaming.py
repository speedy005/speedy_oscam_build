import hashlib
import io

import pytest

from app.services.download_engine.streaming import (
    MAX_STREAM_BYTES,
    MAX_CHUNK_BYTES,
    StreamIntegrityError,
    stream_verified,
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def test_single_chunk():
    data = b"test archive"
    output = io.BytesIO()

    result = stream_verified(
        [data],
        output,
        expected_size=len(data),
        expected_sha256=sha(data),
    )

    assert output.getvalue() == data
    assert result.size_bytes == len(data)
    assert result.sha256 == sha(data)
    assert result.chunks_written == 1


def test_multiple_chunks():
    chunks = [b"abc", b"def", b"ghi"]
    output = io.BytesIO()

    result = stream_verified(
        iter(chunks),
        output,
        expected_size=9,
        expected_sha256=sha(b"abcdefghi"),
    )

    assert result.chunks_written == 3
    assert output.getvalue() == b"abcdefghi"


def test_empty_chunks_ignored():
    result = stream_verified(
        [b"", b"abc", b""],
        io.BytesIO(),
        expected_size=3,
        expected_sha256=sha(b"abc"),
    )

    assert result.chunks_written == 1


def test_uppercase_checksum():
    result = stream_verified(
        [b"abc"],
        io.BytesIO(),
        expected_size=3,
        expected_sha256=sha(b"abc").upper(),
    )

    assert result.sha256 == sha(b"abc")


@pytest.mark.parametrize("size", [
    0,
    -1,
    True,
    False,
    1.5,
    "3",
    None,
    MAX_STREAM_BYTES + 1,
])
def test_invalid_size(size):
    with pytest.raises(StreamIntegrityError):
        stream_verified(
            [b"abc"],
            io.BytesIO(),
            expected_size=size,
            expected_sha256=sha(b"abc"),
        )


@pytest.mark.parametrize("checksum", [
    "",
    "abc",
    "a" * 63,
    "a" * 65,
    "g" * 64,
    None,
    123,
    b"a" * 64,
])
def test_invalid_checksum(checksum):
    with pytest.raises(StreamIntegrityError):
        stream_verified(
            [b"abc"],
            io.BytesIO(),
            expected_size=3,
            expected_sha256=checksum,
        )


@pytest.mark.parametrize("chunk", [
    "abc",
    bytearray(b"abc"),
    None,
    123,
    memoryview(b"abc"),
])
def test_invalid_chunk(chunk):
    with pytest.raises(StreamIntegrityError):
        stream_verified(
            [chunk],
            io.BytesIO(),
            expected_size=3,
            expected_sha256=sha(b"abc"),
        )


def test_wrong_checksum():
    with pytest.raises(
        StreamIntegrityError,
        match="checksum mismatch",
    ):
        stream_verified(
            [b"abc"],
            io.BytesIO(),
            expected_size=3,
            expected_sha256=sha(b"xyz"),
        )


def test_truncated_stream():
    with pytest.raises(
        StreamIntegrityError,
        match="size mismatch",
    ):
        stream_verified(
            [b"ab"],
            io.BytesIO(),
            expected_size=3,
            expected_sha256=sha(b"abc"),
        )


def test_empty_stream():
    with pytest.raises(StreamIntegrityError):
        stream_verified(
            [],
            io.BytesIO(),
            expected_size=3,
            expected_sha256=sha(b"abc"),
        )


def test_oversized_stream():
    output = io.BytesIO()

    with pytest.raises(
        StreamIntegrityError,
        match="exceeds expected size",
    ):
        stream_verified(
            [b"abc", b"def"],
            output,
            expected_size=4,
            expected_sha256=sha(b"abcd"),
        )

    assert output.getvalue() == b"abc"


def test_oversized_chunk():
    data = b"x" * (MAX_CHUNK_BYTES + 1)

    with pytest.raises(
        StreamIntegrityError,
        match="chunk too large",
    ):
        stream_verified(
            [data],
            io.BytesIO(),
            expected_size=len(data),
            expected_sha256=sha(data),
        )


def test_maximum_chunk():
    data = b"x" * MAX_CHUNK_BYTES

    result = stream_verified(
        [data],
        io.BytesIO(),
        expected_size=len(data),
        expected_sha256=sha(data),
    )

    assert result.size_bytes == MAX_CHUNK_BYTES


def test_incomplete_write():
    class ShortWriter:
        def write(self, data):
            return len(data) - 1

    with pytest.raises(
        StreamIntegrityError,
        match="Incomplete stream write",
    ):
        stream_verified(
            [b"abc"],
            ShortWriter(),
            expected_size=3,
            expected_sha256=sha(b"abc"),
        )


def test_storage_failure():
    class FailedWriter:
        def write(self, data):
            raise OSError("Simulated disk failure")

    with pytest.raises(OSError):
        stream_verified(
            [b"abc"],
            FailedWriter(),
            expected_size=3,
            expected_sha256=sha(b"abc"),
        )


def test_interrupted_stream():
    def chunks():
        yield b"abc"
        raise OSError("Simulated connection failure")

    with pytest.raises(OSError):
        stream_verified(
            chunks(),
            io.BytesIO(),
            expected_size=6,
            expected_sha256=sha(b"abcdef"),
        )


def test_large_stream_without_memory_buffer():
    class CountingWriter:
        def __init__(self):
            self.total = 0

        def write(self, data):
            self.total += len(data)
            return len(data)

    chunk = b"x" * 65536
    repetitions = 1024
    digest = hashlib.sha256()

    for _ in range(repetitions):
        digest.update(chunk)

    output = CountingWriter()

    result = stream_verified(
        (chunk for _ in range(repetitions)),
        output,
        expected_size=len(chunk) * repetitions,
        expected_sha256=digest.hexdigest(),
    )

    assert result.size_bytes == 64 * 1024**2
    assert result.chunks_written == repetitions
    assert output.total == result.size_bytes
