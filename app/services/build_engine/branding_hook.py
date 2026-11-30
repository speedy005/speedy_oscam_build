"""Connect prebuild branding to managed build sessions."""

from app.core import config

from app.services.build_info.preferences import (
    BrandingTiming,
)
from app.services.build_info.preferences_storage import (
    load_preferences,
)
from app.services.build_info.prebuild_branding import (
    prepare_prebuild_branding,
)
from app.services.build_engine.workspace_headers import (
    read_workspace_header,
)
from app.services.build_engine.source_resolver import (
    resolve_build_source,
)
from app.services.build_engine.version_info import (
    read_oscam_version,
)
from .target_layout import (
    prebuild_layout_options,
)
from app.services.build_engine.monitor import (
    _atomic_json_write,
)

from app.services.patch_manager.marker import (
    read_patch_marker,
)

import re


def apply_prebuild_branding(coordinator, build_id, command):
    """Apply explicitly selected branding before execution."""

    preferences = load_preferences(config.PROFILE_DIR)

    if (
        not preferences.branding.enabled
        or preferences.timing != BrandingTiming.BEFORE_BUILD
        or not (
            preferences.enable_c
            or preferences.enable_html
        )
    ):
        return {"status": "skipped"}

    if (
        not isinstance(build_id, str)
        or re.fullmatch(r"[a-f0-9]{32}", build_id) is None
    ):
        raise ValueError("Invalid build ID.")

    session = coordinator.monitor.get_session(build_id)

    if session["status"] != "running":
        raise ValueError("Build session is not running.")

    workspace = coordinator.workspaces.validate_workspace(
        build_id
    )

    source_id = session["source_id"]
    toolchain_id = session["toolchain"]

    revision = session.get("source_commit")

    if not revision:
        fingerprint = session.get("source_sha256")

        if (
            isinstance(fingerprint, str)
            and re.fullmatch(r"[0-9a-f]{64}", fingerprint)
        ):
            revision = "sha256-" + fingerprint
        else:
            raise ValueError("Missing source revision.")

    with coordinator.workspaces.open_workspace(
        build_id
    ) as fd:
        config_text = read_workspace_header(
            fd, "config.h"
        )

    patch_marker = None

    if (
        preferences.automatic_metadata
        and preferences.enable_c
    ):
        patch_marker = read_patch_marker(
            workspace
        )

    options = {}

    if (
        preferences.automatic_metadata
        and preferences.enable_c
    ):
        options = prebuild_layout_options(
            toolchain_id,
            command,
        )

    result = prepare_prebuild_branding(
        workspace,
        config.BACKUP_DIR,
        source_id=source_id,
        revision=revision,
        preferences=preferences,
        toolchain_id=toolchain_id,
        command=command,
        config_text=config_text,
        patch_marker=patch_marker,
        publish=True,
        **options,
    )

    _atomic_json_write(
        coordinator.monitor.log_dir
        / "build_info"
        / f"{build_id}.json",
        {
            "schema_version": 1,
            "build_id": build_id,
            "source_id": source_id,
            "revision": revision,
            "source_commit": session.get("source_commit"),
            "source_commit_full": session.get("source_commit_full"),
            "source_sha256": session.get("source_sha256"),
            "patch_marker": (
                patch_marker.to_dict()
                if patch_marker is not None
                else None
            ),
            **result,
        },
    )

    return result
