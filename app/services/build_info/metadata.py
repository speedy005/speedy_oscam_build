"""Structured OSCam build metadata."""

from dataclasses import dataclass, asdict

from .settings import BuildInfoError


def validate_text(value, name, limit=4096):
    if not isinstance(value, str):
        raise BuildInfoError(f"Invalid {name}")

    if len(value) > limit:
        raise BuildInfoError(f"{name} is too long")

    if any(
        ord(char) < 32
        or 127 <= ord(char) <= 159
        or 0xD800 <= ord(char) <= 0xDFFF
        for char in value
    ):
        raise BuildInfoError(
            f"Invalid characters in {name}"
        )


def validate_items(values, name):
    if not isinstance(values, tuple):
        raise BuildInfoError(f"Invalid {name}")

    if len(values) > 100:
        raise BuildInfoError(f"Too many {name}")

    for value in values:
        validate_text(value, name, 512)

        if not value.strip():
            raise BuildInfoError(f"Empty {name} entry")


@dataclass(frozen=True)
class BuildMetadata:
    build_text: str = "by speedy005"
    compiler_flags: str = ""
    compiler_option: str = ""
    compression: str = ""
    toolchain: str = ""
    libraries: tuple[str, ...] = ()
    patches: tuple[str, ...] = ()
    neon: str = ""
    extra_lines: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        for name in (
            "build_text",
            "compiler_flags",
            "compiler_option",
            "compression",
            "toolchain",
            "neon",
        ):
            validate_text(getattr(self, name), name)

        validate_items(self.libraries, "libraries")
        validate_items(self.patches, "patches")

        if not isinstance(self.extra_lines, tuple):
            raise BuildInfoError("Invalid extra lines")

        if len(self.extra_lines) > 100:
            raise BuildInfoError("Too many extra lines")

        for entry in self.extra_lines:
            if (
                not isinstance(entry, tuple)
                or len(entry) != 2
            ):
                raise BuildInfoError("Invalid extra line")

            label, value = entry

            validate_text(label, "label", 64)
            validate_text(value, "value", 512)

            if not label.strip():
                raise BuildInfoError("Empty label")

    def to_dict(self):
        return asdict(self)

    def information_rows(self):
        rows = []

        for label, value in (
            ("Build", self.build_text),
            ("S3 mit", self.compiler_flags),
            ("compiler_option", self.compiler_option),
            ("compress", self.compression),
            ("Toolchain", self.toolchain),
        ):
            if value:
                rows.append((label, value))

        rows.extend(
            ("Bibliothek", value)
            for value in self.libraries
        )

        rows.extend(
            ("Patch", value)
            for value in self.patches
        )

        if self.neon:
            rows.append(("Neon", self.neon))

        rows.extend(self.extra_lines)

        return tuple(rows)
