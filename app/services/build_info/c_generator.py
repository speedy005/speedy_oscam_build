"""Generate marked OSCam metadata statements."""

from .metadata import BuildMetadata, validate_text
from .settings import BuildInfoError


MARKER_START = "/* SPEEDY005_INFO_START */"
MARKER_END = "/* SPEEDY005_INFO_END */"


def escape_c_string(value: str) -> str:
    validate_text(value, "C string", 8192)

    result = []

    for byte in value.encode("utf-8"):
        if byte == 34:
            result.append(r'\"')
        elif byte == 92:
            result.append(r'\\')
        elif byte == 63:
            result.append(r'\?')
        elif 32 <= byte <= 126:
            result.append(chr(byte))
        else:
            result.append(f"\\{byte:03o}")

    return "".join(result)


def generate_information_block(
    metadata: BuildMetadata,
    *,
    indent: str = "\t",
    newline: str = "\n",
) -> bytes:

    if not isinstance(metadata, BuildMetadata):
        raise BuildInfoError("Invalid build metadata")

    if (
        not isinstance(indent, str)
        or len(indent) > 64
        or any(char not in " \t" for char in indent)
    ):
        raise BuildInfoError("Invalid indentation")

    if newline not in ("\n", "\r\n"):
        raise BuildInfoError("Invalid line ending")

    lines = [indent + MARKER_START]

    for label, value in metadata.information_rows():
        content = f"{label:<22}{value}"
        escaped = escape_c_string(content)

        lines.append(
            indent
            + 'fprintf(fp, "%s\\n", "'
            + escaped
            + '");'
        )

    lines.append(indent + MARKER_END)

    return (
        newline.join(lines) + newline
    ).encode("ascii")
