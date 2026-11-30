from pathlib import Path
import re


_ASSIGNMENT = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$"
)


def _decode_value(value: str) -> str:
    """Decode common escapes used in S3 toolchain configuration values."""
    replacements = {
        r"\n": "\n",
        r"\t": "\t",
        r"\r": "\r",
        r"\\": "\\",
        r"\"": '"',
        r"\'": "'",
    }

    for escaped, decoded in replacements.items():
        value = value.replace(escaped, decoded)

    return value


def _find_closing_quote(value: str, quote: str) -> int | None:
    escaped = False

    for index, char in enumerate(value):
        if escaped:
            escaped = False
            continue

        if char == "\\":
            escaped = True
            continue

        if char == quote:
            return index

    return None


def parse_toolchain_config(path: str | Path) -> dict[str, str]:
    """
    Parse an S3 toolchain config without executing shell code.

    Supports:
    - Double- and single-quoted values
    - Multiline quoted values
    - Optional trailing semicolons
    - Comments after assignments
    - Common escaped characters such as literal \\n
    """
    config_path = Path(path)

    if not config_path.is_file():
        raise FileNotFoundError(f"Toolchain config not found: {config_path}")

    lines = config_path.read_text(
        encoding="utf-8",
        errors="replace",
    ).splitlines()

    result: dict[str, str] = {}
    index = 0

    while index < len(lines):
        line = lines[index]
        index += 1

        if not line.strip() or line.lstrip().startswith("#"):
            continue

        match = _ASSIGNMENT.match(line)
        if not match:
            continue

        key, raw_value = match.groups()
        raw_value = raw_value.lstrip()

        if not raw_value:
            result[key] = ""
            continue

        if raw_value[0] in ('"', "'"):
            quote = raw_value[0]
            content = raw_value[1:]

            closing = _find_closing_quote(content, quote)

            while closing is None and index < len(lines):
                content += "\n" + lines[index]
                index += 1
                closing = _find_closing_quote(content, quote)

            if closing is None:
                raise ValueError(
                    f"Unterminated quoted value for '{key}' "
                    f"in {config_path}"
                )

            value = content[:closing]
            result[key] = _decode_value(value)
            continue

        value = raw_value.split("#", 1)[0].strip()

        if value.endswith(";"):
            value = value[:-1].rstrip()

        result[key] = value

    return result
