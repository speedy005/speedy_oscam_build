"""Read configured toolchain context without executing build commands."""

import hashlib
import json
import re

from .config_editor import ConfigEditorError
from .recipe import create_build_recipe
from .target_layout import configured_target


USE_ARGUMENT = re.compile(r"(USE_[A-Z0-9_]+)=1")


def inspect_recipe_context(toolchain_id, command):
    if (
        not isinstance(toolchain_id, str)
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",
            toolchain_id,
        )
        or ".." in toolchain_id
    ):
        raise ConfigEditorError("Invalid toolchain ID.")

    if (
        not isinstance(command, (list, tuple))
        or len(command) > 1024
        or any(not isinstance(item, str) for item in command)
        or list(command[:2]) != ["make", "all"]
    ):
        raise ConfigEditorError("Invalid build recipe.")

    prefixes = [
        item[6:]
        for item in command
        if item.startswith("CROSS=")
    ]

    if len(prefixes) != 1 or not prefixes[0]:
        raise ConfigEditorError("Invalid compiler prefix.")

    flags = set()

    for argument in command[2:]:
        if argument.startswith("USE_"):
            match = USE_ARGUMENT.fullmatch(argument)

            if match is None:
                raise ConfigEditorError(
                    "Unsupported USE argument."
                )

            flags.add(match.group(1))

    target = configured_target(command)

    encoded = json.dumps(
        {
            "toolchain_id": toolchain_id,
            "command": list(command),
        },
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")

    return {
        "toolchain_id": toolchain_id,
        "compiler_prefix": prefixes[0],
        "configured_flags": sorted(flags),
        "recipe_sha256": hashlib.sha256(encoded).hexdigest(),
        "target": (
            {
                "machine": target.machine,
                "bits": target.bits,
                "endian": target.endian,
                "flags": target.flags,
            }
            if target is not None else None
        ),
        "compression_configured": "USE_COMPRESS" in flags,
        "profile_resolved": True,
        "compiler_executed": False,
        "toolchain_verified": False,
        "library_availability_verified": False,
    }


def inspect_toolchain_context(toolchain_id):
    command = create_build_recipe(toolchain_id)

    return inspect_recipe_context(
        toolchain_id,
        command,
    )
