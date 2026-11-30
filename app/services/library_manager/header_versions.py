"""Extract library versions without running a C preprocessor."""

import re


MAX_HEADER_BYTES = 4 * 1024 * 1024


class HeaderVersionError(ValueError):
    pass


DEFINE_PATTERN = re.compile(
    r"^[ \t]*#[ \t]*define[ \t]+"
    r"([A-Za-z_][A-Za-z0-9_]*)"
    r"[ \t]+(.+?)\s*$"
)

VERSION_PATTERN = re.compile(
    r"[0-9]+(?:\.[0-9]+){1,3}"
    r"(?:[-+._]?[A-Za-z][A-Za-z0-9.+_-]*)?"
)


def parse_defines(text):
    if not isinstance(text, str):
        raise HeaderVersionError("Invalid header")

    try:
        size = len(text.encode("utf-8"))
    except UnicodeError as exc:
        raise HeaderVersionError(
            "Invalid header encoding"
        ) from exc

    if size > MAX_HEADER_BYTES or "\x00" in text:
        raise HeaderVersionError(
            "Invalid header content"
        )

    defines = {}
    conflicts = set()

    # Remove comments while preserving line boundaries.
    text = re.sub(
        r"/\*.*?\*/",
        lambda match: "\n" * match.group().count("\n")
        or " ",
        text,
        flags=re.DOTALL,
    )

    for line in text.splitlines():
        line = line.split("//", 1)[0]

        match = DEFINE_PATTERN.fullmatch(line)

        if not match:
            continue

        key, value = match.groups()
        value = value.strip()

        if key in defines and defines[key] != value:
            conflicts.add(key)

        defines[key] = value

    for key in conflicts:
        defines.pop(key, None)

    return defines


def string_version(defines, key):
    value = defines.get(key, "")

    match = re.fullmatch(
        r'"([^"\\]+)"', value
    )

    if not match:
        return None

    version = match.group(1)

    if not VERSION_PATTERN.fullmatch(version):
        return None

    return version


def numeric_version(defines, keys):
    parts = []

    for key in keys:
        value = defines.get(key, "")

        if not re.fullmatch(
            r"[0-9]{1,6}", value
        ):
            return None

        parts.append(str(int(value)))

    return ".".join(parts)


def detect_header_version(library_id, text):
    defines = parse_defines(text)

    if library_id == "openssl":
        version = string_version(
            defines, "OPENSSL_VERSION_STR"
        )

        if version:
            return version

        version = numeric_version(
            defines,
            (
                "OPENSSL_VERSION_MAJOR",
                "OPENSSL_VERSION_MINOR",
                "OPENSSL_VERSION_PATCH",
            ),
        )

        if version:
            return version

        value = defines.get(
            "OPENSSL_VERSION_TEXT", ""
        )

        match = re.fullmatch(
            r'"OpenSSL\s+'
            r'([0-9]+\.[0-9]+\.[0-9]+[a-z]*)'
            r'(?:\s+[^"]*)?"',
            value,
        )

        return match.group(1) if match else None

    if library_id == "curl":
        return (
            string_version(
                defines, "LIBCURL_VERSION"
            )
            or numeric_version(
                defines,
                (
                    "LIBCURL_VERSION_MAJOR",
                    "LIBCURL_VERSION_MINOR",
                    "LIBCURL_VERSION_PATCH",
                ),
            )
        )

    if library_id == "zlib":
        return string_version(
            defines, "ZLIB_VERSION"
        )

    if library_id == "mbedtls":
        return (
            string_version(
                defines, "MBEDTLS_VERSION_STRING"
            )
            or numeric_version(
                defines,
                (
                    "MBEDTLS_VERSION_MAJOR",
                    "MBEDTLS_VERSION_MINOR",
                    "MBEDTLS_VERSION_PATCH",
                ),
            )
        )

    # API versions are not package versions.
    return None
