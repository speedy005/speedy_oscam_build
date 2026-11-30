"""Protected local library inspection for Configuration Studio."""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from app.core import config

from app.services.toolchain_manager.build_access import (
    toolchain_build_access,
    ToolchainBuildAccessError,
)

from .recipe import create_build_recipe

from .config_toolchain import inspect_recipe_context

from .target_layout import (
    prebuild_layout_options,
    multiarch_directories,
)

from .config_library_inventory import (
    DEFAULT_LIBRARY_DIRS,
    inspect_required_libraries,
)


def unavailable_inventory(required, reason):
    return {
        "status": "unavailable",
        "reason": str(reason)[:512],
        "scope": "target_sysroot_linker_candidates",
        "records": [
            {
                "name": name,
                "status": "unavailable",
                "files": [],
                "headers": [],
                "version_metadata": None,
                "link_verified": False,
            }
            for name in sorted(set(required))
        ],
        "host_fallback": False,
        "compiler_executed": False,
        "link_verified": False,
        "abi_verified": False,
        "library_availability_verified": False,
    }


def inspect_studio_library_inventory(toolchain, libraries):
    required = libraries["external_libraries"]

    if not toolchain.get("profile_resolved"):
        return unavailable_inventory(
            required,
            "No toolchain profile resolved.",
        )

    toolchain_id = toolchain["toolchain_id"]

    try:
        guard = (
            nullcontext()
            if toolchain_id == "native"
            else toolchain_build_access(
                Path(config.TOOLCHAIN_DIR)
            )
        )

        with guard:
            command = create_build_recipe(toolchain_id)

            context = inspect_recipe_context(
                toolchain_id,
                command,
            )

            if (
                context["recipe_sha256"]
                != toolchain["recipe_sha256"]
            ):
                return unavailable_inventory(
                    required,
                    "Toolchain profile changed. Refresh required.",
                )

            options = prebuild_layout_options(
                toolchain_id,
                command,
            )

            if not options or not options.get("sysroot"):
                return unavailable_inventory(
                    required,
                    "Dedicated target sysroot not available.",
                )

            root = Path(options["sysroot"])

            target = context["target"]

            library_dirs = DEFAULT_LIBRARY_DIRS

            if target is not None:
                multi_lib, _, _ = multiarch_directories(
                    root,
                    SimpleNamespace(**target),
                )

                library_dirs = tuple(dict.fromkeys(
                    multi_lib + library_dirs
                ))

            result = inspect_required_libraries(
                root,
                required,
                target=target,
                library_dirs=library_dirs,
                include_dirs=options["include_dirs"],
                pkgconfig_dirs=options["pkgconfig_dirs"],
            )

            latest = inspect_recipe_context(
                toolchain_id,
                create_build_recipe(toolchain_id),
            )

            if (
                latest["recipe_sha256"]
                != context["recipe_sha256"]
            ):
                return unavailable_inventory(
                    required,
                    "Toolchain profile changed during inspection.",
                )

            result["toolchain_id"] = toolchain_id
            result["recipe_sha256"] = context["recipe_sha256"]

            return result

    except (
        OSError,
        ValueError,
        ToolchainBuildAccessError,
    ) as exc:
        return unavailable_inventory(required, exc)
