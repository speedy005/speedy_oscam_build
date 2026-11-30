"""Collect build metadata without executing build commands."""

import re
import shlex

from .metadata import BuildMetadata, validate_text
from .settings import BuildInfoError
from app.services.build_engine.config_options import (
    parse_enabled_options,
)
from app.services.patch_manager.marker import PatchMarker


OPTIMIZATION = re.compile(
    r"-O(?:[0-3]|s|z|g|fast)?"
)

FLAG_VARIABLES = (
    "EXTRA_CC_OPTS",
    "EXTRA_CFLAGS",
    "EXTRA_LDFLAGS",
)


def extract_recipe_options(command):
    """Read existing make arguments without executing them."""

    if (
        not isinstance(command, (list, tuple))
        or not command
        or command[0] != "make"
        or len(command) > 256
    ):
        raise BuildInfoError("Invalid build recipe")

    options = {}

    for argument in command:
        validate_text(argument, "recipe argument")

        key, separator, value = argument.partition("=")

        if not separator:
            continue

        if not re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*", key
        ):
            raise BuildInfoError("Invalid recipe variable")

        if key in options:
            if options[key] != value:
                raise BuildInfoError(
                    f"Conflicting recipe variable: {key}"
                )

        options[key] = value

    return options


def extract_optimization(flags):
    validate_text(flags, "compiler flags")

    try:
        tokens = shlex.split(flags)
    except ValueError as exc:
        raise BuildInfoError(
            "Invalid compiler flags"
        ) from exc

    found = tuple(
        token for token in tokens
        if OPTIMIZATION.fullmatch(token)
    )

    unique = tuple(dict.fromkeys(found))

    if len(unique) == 1:
        return unique[0]

    # Do not guess the final optimization when
    # different options occur in the recipe.
    return ""


def collect_build_metadata(
    *,
    toolchain_id,
    command,
    config_text,
    patch_marker=None,
    compression_enabled=None,
    libraries=(),
    build_text="by speedy005",
):
    """Create metadata from verified configuration inputs."""

    validate_text(toolchain_id, "toolchain", 256)

    if not toolchain_id.strip():
        raise BuildInfoError("Missing toolchain")

    if (
        not isinstance(config_text, str)
        or len(config_text) > 16 * 1024 * 1024
        or "\x00" in config_text
    ):
        raise BuildInfoError("Invalid OSCam configuration")

    if (
        compression_enabled is not None
        and type(compression_enabled) is not bool
    ):
        raise BuildInfoError(
            "Invalid compression setting"
        )

    if (
        patch_marker is not None
        and not isinstance(patch_marker, PatchMarker)
    ):
        raise BuildInfoError("Invalid patch marker")

    options = extract_recipe_options(command)

    compiler_flags = " ".join(
        options.get(name, "").strip()
        for name in FLAG_VARIABLES[:2]
        if options.get(name, "").strip()
    )

    optimization = extract_optimization(
        compiler_flags
    )

    enabled = parse_enabled_options(config_text)

    neon = (
        "ja (konfiguriert)"
        if "WITH_ARM_NEON" in enabled
        else ""
    )

    compression = ""

    if compression_enabled is True:
        compression = "ja (konfiguriert)"
    elif compression_enabled is False:
        compression = "nein (konfiguriert)"

    patches = ()

    if patch_marker is not None:
        patches = tuple(
            patch.name
            for patch in patch_marker.patches
        )

    extra = []

    if options.get("CROSS"):
        extra.append(
            ("Compiler-Praefix", options["CROSS"])
        )

    if options.get("EXTRA_LDFLAGS"):
        extra.append(
            ("Linker-Flags", options["EXTRA_LDFLAGS"])
        )

    use_flags = tuple(
        key for key, value in sorted(options.items())
        if key.startswith("USE_") and value == "1"
    )

    if use_flags:
        extra.append(
            ("Build-Optionen", " ".join(use_flags))
        )

    return BuildMetadata(
        build_text=build_text,
        compiler_flags=compiler_flags,
        compiler_option=optimization,
        compression=compression,
        toolchain=toolchain_id,
        libraries=libraries,
        patches=patches,
        neon=neon,
        extra_lines=tuple(extra),
    )
