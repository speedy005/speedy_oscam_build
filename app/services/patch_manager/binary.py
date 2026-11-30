"""Validation helpers for Git binary patches."""

GIT_BASE85 = (
    "0123456789"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz"
    "!#$%&()*+-;<=>?@^_`{|}~"
)

BASE85_VALUES = {
    char: index
    for index, char in enumerate(GIT_BASE85)
}


class BinaryPatchError(ValueError):
    """Malformed Git binary patch data."""


def decode_binary_line(line: str) -> bytes:
    """Decode one Git binary patch payload line."""

    if not line:
        raise BinaryPatchError("Empty binary payload line.")

    prefix = line[0]

    if "A" <= prefix <= "Z":
        size = ord(prefix) - ord("A") + 1
    elif "a" <= prefix <= "z":
        size = ord(prefix) - ord("a") + 27
    else:
        raise BinaryPatchError("Invalid binary length prefix.")

    payload = line[1:]
    expected = ((size + 3) // 4) * 5

    if len(payload) != expected:
        raise BinaryPatchError("Invalid binary payload length.")

    decoded = bytearray()

    for offset in range(0, len(payload), 5):
        value = 0

        for char in payload[offset:offset + 5]:
            if char not in BASE85_VALUES:
                raise BinaryPatchError(
                    "Invalid Git Base85 character."
                )

            value = value * 85 + BASE85_VALUES[char]

        if value > 0xFFFFFFFF:
            raise BinaryPatchError(
                "Git Base85 integer overflow."
            )

        decoded.extend(value.to_bytes(4, "big"))

    return bytes(decoded[:size])


MAX_BINARY_BLOCK_BYTES = 64 * 1024 * 1024


def decompress_binary_block(
    lines: list[str],
    expected_size: int,
) -> bytes:
    """Decode and decompress a bounded Git binary block."""
    import zlib

    if (
        type(expected_size) is not int
        or expected_size < 0
        or expected_size > MAX_BINARY_BLOCK_BYTES
    ):
        raise BinaryPatchError(
            "Invalid binary block size."
        )

    if not lines:
        raise BinaryPatchError(
            "Missing binary payload."
        )

    decoder = zlib.decompressobj()
    output = bytearray()
    compressed_size = 0

    try:
        for line in lines:
            if decoder.eof:
                raise BinaryPatchError(
                    "Unexpected trailing binary data."
                )

            chunk = decode_binary_line(line)
            compressed_size += len(chunk)

            if compressed_size > MAX_BINARY_BLOCK_BYTES:
                raise BinaryPatchError(
                    "Compressed binary block too large."
                )

            remaining = expected_size - len(output)

            output.extend(
                decoder.decompress(
                    chunk,
                    remaining + 1,
                )
            )

            if len(output) > expected_size:
                raise BinaryPatchError(
                    "Binary block exceeds declared size."
                )

            if decoder.unconsumed_tail:
                raise BinaryPatchError(
                    "Binary block exceeds output limit."
                )

            if decoder.unused_data:
                raise BinaryPatchError(
                    "Unexpected trailing binary data."
                )

    except zlib.error as exc:
        raise BinaryPatchError(
            "Invalid Zlib binary stream."
        ) from exc

    if not decoder.eof:
        raise BinaryPatchError(
            "Incomplete Zlib binary stream."
        )

    if len(output) != expected_size:
        raise BinaryPatchError(
            "Binary block size mismatch."
        )

    return bytes(output)


def _read_delta_size(
    data: bytes,
    position: int,
) -> tuple[int, int]:
    """Read a bounded Git delta variable-length size."""

    value = 0
    shift = 0

    for _ in range(5):
        if position >= len(data):
            raise BinaryPatchError(
                "Incomplete delta size."
            )

        byte = data[position]
        position += 1

        value |= (byte & 0x7F) << shift

        if value > MAX_BINARY_BLOCK_BYTES:
            raise BinaryPatchError(
                "Delta size exceeds limit."
            )

        if not byte & 0x80:
            return value, position

        shift += 7

    raise BinaryPatchError(
        "Invalid delta size encoding."
    )


def validate_delta_block(
    data: bytes,
) -> tuple[int, int]:
    """Validate Git delta instructions without applying them."""

    if len(data) > MAX_BINARY_BLOCK_BYTES:
        raise BinaryPatchError(
            "Delta block exceeds limit."
        )

    source_size, position = _read_delta_size(data, 0)

    target_size, position = _read_delta_size(
        data, position
    )

    produced = 0

    while position < len(data):
        opcode = data[position]
        position += 1

        if opcode == 0:
            raise BinaryPatchError(
                "Invalid zero delta opcode."
            )

        if opcode & 0x80:
            offset = 0
            size = 0

            for index in range(4):
                if opcode & (1 << index):
                    if position >= len(data):
                        raise BinaryPatchError(
                            "Incomplete delta copy offset."
                        )

                    offset |= data[position] << (
                        index * 8
                    )
                    position += 1

            for index in range(3):
                if opcode & (1 << (index + 4)):
                    if position >= len(data):
                        raise BinaryPatchError(
                            "Incomplete delta copy size."
                        )

                    size |= data[position] << (
                        index * 8
                    )
                    position += 1

            if size == 0:
                size = 65536

            if offset + size > source_size:
                raise BinaryPatchError(
                    "Delta copy exceeds source size."
                )

            produced += size

        else:
            size = opcode

            if position + size > len(data):
                raise BinaryPatchError(
                    "Incomplete delta insertion."
                )

            position += size
            produced += size

        if produced > target_size:
            raise BinaryPatchError(
                "Delta exceeds target size."
            )

    if produced != target_size:
        raise BinaryPatchError(
            "Delta target size mismatch."
        )

    return source_size, target_size


from dataclasses import dataclass
import hashlib
import re


@dataclass(frozen=True)
class BinaryBlockInfo:
    kind: str
    declared_size: int
    compressed_size: int
    sha256: str
    source_size: int | None
    target_size: int


def validate_binary_block(
    header: str,
    payload: list[str],
) -> BinaryBlockInfo:
    """Validate one complete Git binary block."""

    match = re.fullmatch(
        r"(literal|delta) ([0-9]{1,8})",
        header,
    )

    if match is None:
        raise BinaryPatchError(
            "Invalid binary block header."
        )

    kind = match.group(1)
    declared_size = int(match.group(2))

    data = decompress_binary_block(
        payload,
        declared_size,
    )

    compressed_size = sum(
        len(decode_binary_line(line))
        for line in payload
    )

    if kind == "delta":
        source_size, target_size = (
            validate_delta_block(data)
        )
    else:
        source_size = None
        target_size = len(data)

    return BinaryBlockInfo(
        kind=kind,
        declared_size=declared_size,
        compressed_size=compressed_size,
        sha256=hashlib.sha256(data).hexdigest(),
        source_size=source_size,
        target_size=target_size,
    )


@dataclass(frozen=True)
class BinarySectionInfo:
    forward: BinaryBlockInfo
    reverse: BinaryBlockInfo | None


def validate_binary_sections(
    metadata: tuple[str, ...],
) -> tuple[BinarySectionInfo, ...]:
    """Validate complete Git binary patch sections."""

    sections = []
    index = 0

    while index < len(metadata):
        line = metadata[index]

        if line != "GIT binary patch":
            if line.startswith(("literal ", "delta ")):
                raise BinaryPatchError(
                    "Unexpected binary block header."
                )

            index += 1
            continue

        index += 1
        blocks = []

        while (
            index < len(metadata)
            and metadata[index].startswith(
                ("literal ", "delta ")
            )
        ):
            if len(blocks) >= 2:
                raise BinaryPatchError(
                    "Too many binary blocks."
                )

            header = metadata[index]
            index += 1
            payload = []

            while (
                index < len(metadata)
                and metadata[index] != ""
            ):
                payload.append(metadata[index])
                index += 1

            if index >= len(metadata):
                raise BinaryPatchError(
                    "Missing binary block separator."
                )

            blocks.append(
                validate_binary_block(
                    header,
                    payload,
                )
            )

            index += 1

        if not blocks:
            raise BinaryPatchError(
                "Missing forward binary block."
            )

        forward = blocks[0]
        reverse = blocks[1] if len(blocks) == 2 else None

        if reverse is not None:
            if (
                forward.source_size is not None
                and forward.source_size
                != reverse.target_size
            ):
                raise BinaryPatchError(
                    "Forward delta source size mismatch."
                )

            if (
                reverse.source_size is not None
                and reverse.source_size
                != forward.target_size
            ):
                raise BinaryPatchError(
                    "Reverse delta source size mismatch."
                )

        sections.append(
            BinarySectionInfo(
                forward=forward,
                reverse=reverse,
            )
        )

    return tuple(sections)
