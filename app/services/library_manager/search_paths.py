"""Safe target-relative ELF library search paths."""

from pathlib import PurePosixPath
import re


class LibrarySearchPathError(ValueError):
    """Unsafe or unsupported target search path."""


DEFAULT_SEARCH_PATHS = (
    "lib",
    "usr/lib",
)


def normalize_target_path(value):
    """Normalize a path within the virtual target root."""

    if not isinstance(value, str) or not value:
        raise LibrarySearchPathError(
            "Invalid target path."
        )

    if (
        chr(92) in value
        or "$" in value
        or any(
            ord(char) < 32 or ord(char) == 127
            for char in value
        )
    ):
        raise LibrarySearchPathError(
            "Unsafe target path."
        )

    parts = []

    for part in value.split("/"):
        if part in ("", "."):
            continue

        if part == "..":
            if not parts:
                raise LibrarySearchPathError(
                    "Target path escapes sysroot."
                )

            parts.pop()
        else:
            parts.append(part)

    return "/".join(parts) or "."


def expand_search_path(value, object_path):
    """Expand ORIGIN relative to the target object."""

    if not isinstance(value, str) or not value:
        raise LibrarySearchPathError(
            "Empty search path is not permitted."
        )

    if (
        not isinstance(object_path, str)
        or not object_path.startswith("/")
        or object_path.endswith("/")
    ):
        raise LibrarySearchPathError(
            "Object path must be target-absolute."
        )

    normalized = normalize_target_path(object_path)

    if normalized == ".":
        raise LibrarySearchPathError(
            "Invalid target object path."
        )

    origin = "/" + str(
        PurePosixPath(normalized).parent
    )

    expanded = re.sub(
        r"[$](?:[{]ORIGIN[}]|ORIGIN(?![A-Za-z0-9_]))",
        lambda match: origin,
        value,
    )

    if "$" in expanded:
        raise LibrarySearchPathError(
            "Unsupported dynamic path token."
        )

    if not expanded.startswith("/"):
        raise LibrarySearchPathError(
            "Relative search path is not permitted."
        )

    return normalize_target_path(expanded)


def parse_search_paths(
    value,
    object_path,
    *,
    max_paths=128,
):
    """Parse colon-separated target search paths."""

    if type(max_paths) is not int or max_paths <= 0:
        raise LibrarySearchPathError(
            "Invalid search path limit."
        )

    if value is None:
        return ()

    if not isinstance(value, str):
        raise LibrarySearchPathError(
            "Invalid search path value."
        )

    entries = value.split(":")

    if len(entries) > max_paths:
        raise LibrarySearchPathError(
            "Search path limit exceeded."
        )

    result = []

    for entry in entries:
        expanded = expand_search_path(
            entry, object_path
        )

        if expanded not in result:
            result.append(expanded)

    return tuple(result)


def effective_search_paths(
    metadata,
    object_path,
    *,
    default_paths=DEFAULT_SEARCH_PATHS,
):
    """Return a restricted direct-dependency search order."""

    if metadata.runpath is not None:
        value = metadata.runpath
    else:
        value = metadata.rpath

    result = list(
        parse_search_paths(value, object_path)
    )

    if not isinstance(default_paths, (tuple, list)):
        raise LibrarySearchPathError(
            "Invalid default search paths."
        )

    for entry in default_paths:
        normalized = normalize_target_path(entry)

        if normalized not in result:
            result.append(normalized)

    return tuple(result)


def interpreter_relative_path(value):
    """Map a target interpreter to a sysroot-relative path."""

    if value is None:
        return None

    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or value.endswith("/")
    ):
        raise LibrarySearchPathError(
            "Invalid target interpreter path."
        )

    result = normalize_target_path(value)

    if result == ".":
        raise LibrarySearchPathError(
            "Invalid target interpreter path."
        )

    return result
