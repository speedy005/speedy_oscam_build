"""Read pkg-config metadata without executing external programs."""

from dataclasses import dataclass
import re


MAX_PC_BYTES = 256 * 1024
MAX_EXPANDED_LENGTH = 65536
MAX_VARIABLE_DEPTH = 32

VARIABLE_NAME = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*"
)

VARIABLE_REFERENCE = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}"
)

FIELD_NAME = re.compile(
    r"[A-Za-z][A-Za-z0-9_.-]*"
)


class PkgConfigError(ValueError):
    pass


@dataclass(frozen=True)
class PkgConfigInfo:
    name: str
    version: str
    description: str
    libs: str
    libs_private: str
    cflags: str
    requires: str
    requires_private: str
    variables: tuple[tuple[str, str], ...]


def parse_pkgconfig(text):
    if not isinstance(text, str):
        raise PkgConfigError("Invalid pkg-config input")

    try:
        size = len(text.encode("utf-8"))
    except UnicodeError as exc:
        raise PkgConfigError("Invalid encoding") from exc

    if size > MAX_PC_BYTES or "\x00" in text:
        raise PkgConfigError("Invalid pkg-config content")

    variables = {}
    fields = {}
    pending = ""

    for raw_line in text.splitlines():
        line = pending + raw_line

        if line.endswith("\\"):
            pending = line[:-1]
            continue

        pending = ""
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        match = re.fullmatch(
            r"([A-Za-z_][A-Za-z0-9_]*)"
            r"\s*=\s*(.*)",
            line,
        )

        if match:
            key, value = match.groups()

            if key in variables:
                raise PkgConfigError(
                    f"Duplicate variable: {key}"
                )

            variables[key] = value
            continue

        key, separator, value = line.partition(":")
        key = key.strip()

        if (
            not separator
            or FIELD_NAME.fullmatch(key) is None
        ):
            raise PkgConfigError(
                "Invalid pkg-config line"
            )

        if key in fields:
            raise PkgConfigError(
                f"Duplicate field: {key}"
            )

        fields[key] = value.strip()

    if pending:
        raise PkgConfigError(
            "Incomplete line continuation"
        )

    resolved = {}

    def resolve_variable(name, stack):
        if name in stack:
            raise PkgConfigError(
                f"Circular variable: {name}"
            )

        if len(stack) >= MAX_VARIABLE_DEPTH:
            raise PkgConfigError(
                "Variable nesting too deep"
            )

        if name in resolved:
            return resolved[name]

        if name not in variables:
            raise PkgConfigError(
                f"Unknown variable: {name}"
            )

        value = expand(
            variables[name],
            stack + (name,),
        )

        resolved[name] = value
        return value

    def expand(value, stack=()):
        parts = []
        length = 0
        position = 0

        for match in VARIABLE_REFERENCE.finditer(value):
            literal = value[position:match.start()]
            replacement = resolve_variable(
                match.group(1), stack
            )

            length += len(literal) + len(replacement)

            if length > MAX_EXPANDED_LENGTH:
                raise PkgConfigError(
                    "Expanded value too large"
                )

            parts.extend((literal, replacement))
            position = match.end()

        tail = value[position:]
        length += len(tail)

        if length > MAX_EXPANDED_LENGTH:
            raise PkgConfigError(
                "Expanded value too large"
            )

        parts.append(tail)
        result = "".join(parts)

        if "${" in result:
            raise PkgConfigError(
                "Unresolved variable reference"
            )

        return result

    for name in variables:
        resolve_variable(name, ())

    expanded = {
        key: expand(value)
        for key, value in fields.items()
    }

    for required in ("Name", "Version"):
        if not expanded.get(required, "").strip():
            raise PkgConfigError(
                f"Missing field: {required}"
            )

    return PkgConfigInfo(
        name=expanded["Name"],
        version=expanded["Version"],
        description=expanded.get("Description", ""),
        libs=expanded.get("Libs", ""),
        libs_private=expanded.get("Libs.private", ""),
        cflags=expanded.get("Cflags", ""),
        requires=expanded.get("Requires", ""),
        requires_private=expanded.get(
            "Requires.private", ""
        ),
        variables=tuple(sorted(resolved.items())),
    )
