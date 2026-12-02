import base64

import pytest

from app.services.patch_manager.binary import (
    BinaryPatchError,
    GIT_BASE85,
    decode_binary_line,
)


def test_git_base85_alphabet():
    assert len(GIT_BASE85) == 85
    assert len(set(GIT_BASE85)) == 85


@pytest.mark.parametrize("size", range(1, 53))
def test_decode_binary_line(size):
    original = bytes(range(size))

    if size <= 26:
        prefix = chr(ord("A") + size - 1)
    else:
        prefix = chr(ord("a") + size - 27)

    encoded = base64.b85encode(
        original,
        pad=True,
    ).decode("ascii")

    assert decode_binary_line(
        prefix + encoded
    ) == original


@pytest.mark.parametrize(
    "line",
    [
        "",
        "0",
        "!",
        "A",
        "A0000",
        "A000000",
        "A0000:",
        "A0000 ",
        "A~~~~~",
    ],
)
def test_rejects_invalid_binary_line(line):
    with pytest.raises(BinaryPatchError):
        decode_binary_line(line)


def _encode_binary_payload(data):
    lines = []

    for offset in range(0, len(data), 52):
        chunk = data[offset:offset + 52]
        size = len(chunk)

        if size <= 26:
            prefix = chr(ord("A") + size - 1)
        else:
            prefix = chr(ord("a") + size - 27)

        lines.append(
            prefix
            + base64.b85encode(
                chunk, pad=True
            ).decode("ascii")
        )

    return lines


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"hello",
        bytes(range(256)),
        b"A" * 40331,
        bytes(range(256)) * 100,
    ],
)
def test_decompress_binary_block(data):
    import zlib
    from app.services.patch_manager.binary import (
        decompress_binary_block,
    )

    lines = _encode_binary_payload(
        zlib.compress(data)
    )

    assert decompress_binary_block(
        lines, len(data)
    ) == data


@pytest.mark.parametrize(
    "size",
    [-1, 64 * 1024 * 1024 + 1, True, 1.5],
)
def test_rejects_invalid_binary_block_size(size):
    from app.services.patch_manager.binary import (
        decompress_binary_block,
    )

    with pytest.raises(BinaryPatchError):
        decompress_binary_block([], size)


@pytest.mark.parametrize(
    "size",
    [0, 2, 4, 100],
)
def test_rejects_binary_size_mismatch(size):
    import zlib
    from app.services.patch_manager.binary import (
        decompress_binary_block,
    )

    lines = _encode_binary_payload(
        zlib.compress(b"abc")
    )

    with pytest.raises(BinaryPatchError):
        decompress_binary_block(lines, size)


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "invalid",
        "truncated",
        "trailing",
        "second_stream",
        "extra_line",
    ],
)
def test_rejects_invalid_zlib_stream(case):
    import zlib
    from app.services.patch_manager.binary import (
        decompress_binary_block,
    )

    compressed = zlib.compress(b"abc")

    if case == "missing":
        lines = []
    elif case == "invalid":
        lines = _encode_binary_payload(b"invalid")
    elif case == "truncated":
        lines = _encode_binary_payload(compressed[:-1])
    elif case == "trailing":
        lines = _encode_binary_payload(compressed + b"x")
    elif case == "second_stream":
        lines = _encode_binary_payload(
            compressed + zlib.compress(b"xyz")
        )
    else:
        lines = (
            _encode_binary_payload(compressed)
            + _encode_binary_payload(b"x")
        )

    with pytest.raises(BinaryPatchError):
        decompress_binary_block(lines, 3)


def test_rejects_excessive_decompression():
    import zlib
    from app.services.patch_manager.binary import (
        decompress_binary_block,
    )

    lines = _encode_binary_payload(
        zlib.compress(b"A" * 1000000)
    )

    with pytest.raises(BinaryPatchError):
        decompress_binary_block(lines, 10)


@pytest.mark.parametrize(
    "data, expected",
    [
        (b"\x00\x00", (0, 0)),
        (b"\x00\x03\x03abc", (0, 3)),
        (b"\x05\x03\x90\x03", (5, 3)),
        (b"\x05\x02\x91\x01\x02", (5, 2)),
        (b"\x05\x05\x90\x03\x02xy", (5, 5)),
        (b"\x80\x80\x04\x80\x80\x04\x80",
         (65536, 65536)),
    ],
)
def test_validate_delta_block(data, expected):
    from app.services.patch_manager.binary import (
        validate_delta_block,
    )

    assert validate_delta_block(data) == expected


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x01",
        b"\x80",
        b"\x80\x80\x80\x80\x80\x00",
        b"\x00\x00\x00",
        b"\x00\x03\x03ab",
        b"\x00\x02\x03abc",
        b"\x00\x04\x03abc",
        b"\x05\x03\x91",
        b"\x05\x03\x90",
        b"\x05\x03\x91\x04\x03",
        b"\x01\x01\x80",
        b"\x05\x03",
        b"\x81\x80\x80\x20\x00",
    ],
)
def test_rejects_invalid_delta_block(data):
    from app.services.patch_manager.binary import (
        validate_delta_block,
    )

    with pytest.raises(BinaryPatchError):
        validate_delta_block(data)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"hello",
        bytes(range(256)),
        b"A" * 40331,
    ],
)
def test_validate_literal_binary_block(data):
    import hashlib
    import zlib

    from app.services.patch_manager.binary import (
        validate_binary_block,
    )

    compressed = zlib.compress(data)
    payload = _encode_binary_payload(compressed)

    info = validate_binary_block(
        f"literal {len(data)}",
        payload,
    )

    assert info.kind == "literal"
    assert info.declared_size == len(data)
    assert info.compressed_size == len(compressed)
    assert info.source_size is None
    assert info.target_size == len(data)
    assert info.sha256 == hashlib.sha256(
        data
    ).hexdigest()


@pytest.mark.parametrize(
    "data, source_size, target_size",
    [
        (b"\x00\x00", 0, 0),
        (b"\x00\x03\x03abc", 0, 3),
        (b"\x05\x03\x90\x03", 5, 3),
        (b"\x05\x05\x90\x03\x02xy", 5, 5),
    ],
)
def test_validate_delta_binary_block(
    data, source_size, target_size
):
    import hashlib
    import zlib

    from app.services.patch_manager.binary import (
        validate_binary_block,
    )

    compressed = zlib.compress(data)

    info = validate_binary_block(
        f"delta {len(data)}",
        _encode_binary_payload(compressed),
    )

    assert info.kind == "delta"
    assert info.declared_size == len(data)
    assert info.compressed_size == len(compressed)
    assert info.source_size == source_size
    assert info.target_size == target_size
    assert info.sha256 == hashlib.sha256(
        data
    ).hexdigest()


@pytest.mark.parametrize(
    "header",
    [
        "",
        "binary 3",
        "literal -1",
        "literal +3",
        "literal",
        "delta",
        "literal 3 extra",
        "literal 999999999",
        "literal 67108865",
        "delta 67108865",
    ],
)
def test_rejects_invalid_binary_block_header(header):
    import zlib

    from app.services.patch_manager.binary import (
        validate_binary_block,
    )

    payload = _encode_binary_payload(
        zlib.compress(b"abc")
    )

    with pytest.raises(BinaryPatchError):
        validate_binary_block(header, payload)


def test_rejects_invalid_delta_after_decompression():
    import zlib

    from app.services.patch_manager.binary import (
        validate_binary_block,
    )

    data = b"\x00\x03\x03ab"

    payload = _encode_binary_payload(
        zlib.compress(data)
    )

    with pytest.raises(BinaryPatchError):
        validate_binary_block(
            f"delta {len(data)}",
            payload,
        )


def test_binary_block_info_is_immutable():
    import zlib
    from dataclasses import FrozenInstanceError

    from app.services.patch_manager.binary import (
        validate_binary_block,
    )

    info = validate_binary_block(
        "literal 3",
        _encode_binary_payload(
            zlib.compress(b"abc")
        ),
    )

    with pytest.raises(FrozenInstanceError):
        info.target_size = 999


def _make_binary_block(kind, data):
    import zlib

    return [
        f"{kind} {len(data)}",
        *_encode_binary_payload(zlib.compress(data)),
        "",
    ]


def test_binary_sections_without_binary_data():
    from app.services.patch_manager.binary import (
        validate_binary_sections,
    )

    assert validate_binary_sections((
        "--- a/test.txt",
        "+++ b/test.txt",
    )) == ()


@pytest.mark.parametrize("with_reverse", [False, True])
def test_literal_binary_section(with_reverse):
    from app.services.patch_manager.binary import (
        validate_binary_sections,
    )

    metadata = [
        "GIT binary patch",
        *_make_binary_block("literal", b"abc"),
    ]

    if with_reverse:
        metadata.extend(
            _make_binary_block("literal", b"")
        )

    sections = validate_binary_sections(tuple(metadata))

    assert len(sections) == 1
    assert sections[0].forward.target_size == 3

    if with_reverse:
        assert sections[0].reverse.target_size == 0
    else:
        assert sections[0].reverse is None


def test_multiple_binary_sections():
    from app.services.patch_manager.binary import (
        validate_binary_sections,
    )

    metadata = (
        "GIT binary patch",
        *_make_binary_block("literal", b"abc"),
        "diff --git a/second.bin b/second.bin",
        "GIT binary patch",
        *_make_binary_block("literal", b"12345"),
    )

    sections = validate_binary_sections(metadata)

    assert len(sections) == 2
    assert sections[0].forward.target_size == 3
    assert sections[1].forward.target_size == 5


def test_matching_delta_binary_section():
    from app.services.patch_manager.binary import (
        validate_binary_sections,
    )

    metadata = (
        "GIT binary patch",
        *_make_binary_block(
            "delta", b"\x05\x03\x90\x03"
        ),
        *_make_binary_block("literal", b"12345"),
    )

    sections = validate_binary_sections(metadata)

    assert sections[0].forward.source_size == 5
    assert sections[0].forward.target_size == 3
    assert sections[0].reverse.target_size == 5


@pytest.mark.parametrize("reverse_delta", [False, True])
def test_rejects_inconsistent_binary_sizes(reverse_delta):
    from app.services.patch_manager.binary import (
        validate_binary_sections,
    )

    delta = _make_binary_block(
        "delta", b"\x05\x03\x90\x03"
    )

    literal = _make_binary_block("literal", b"1234")

    if reverse_delta:
        blocks = literal + delta
    else:
        blocks = delta + literal

    with pytest.raises(BinaryPatchError):
        validate_binary_sections((
            "GIT binary patch",
            *blocks,
        ))


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "empty_payload",
        "missing_separator",
        "three_blocks",
        "orphan_block",
        "invalid_header",
    ],
)
def test_rejects_invalid_binary_section(case):
    from app.services.patch_manager.binary import (
        validate_binary_sections,
    )

    block = _make_binary_block("literal", b"abc")

    if case == "missing":
        metadata = ["GIT binary patch"]
    elif case == "empty_payload":
        metadata = ["GIT binary patch", "literal 3", ""]
    elif case == "missing_separator":
        metadata = ["GIT binary patch", *block[:-1]]
    elif case == "three_blocks":
        metadata = ["GIT binary patch", *(block * 3)]
    elif case == "orphan_block":
        metadata = block
    else:
        metadata = ["GIT binary patch", "invalid 3"]

    with pytest.raises(BinaryPatchError):
        validate_binary_sections(tuple(metadata))
