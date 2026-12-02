"""Apply S3 preferences through the existing configuration transaction."""

from pathlib import Path

from app.core import config
from app.services.build_engine import config_apply
from app.services.build_engine.nitro_features import (
    preview_nitro_configuration,
)


def apply_nitro_features(
    build_id,
    snapshot,
    *,
    access,
):
    selection = snapshot.feature_values()

    if selection is None:
        return None

    monitor = access["monitor"]
    session = monitor.get_session(build_id)

    if session.get("status") != "running":
        raise ValueError("Build session is not running.")

    toolchain_id = session.get("toolchain")

    if not toolchain_id:
        raise ValueError("Toolchain profile not resolved.")

    with config_apply.patch_build_access(
        build_id, **access
    ) as workspace:
        with config_apply.lock_workspace(workspace) as root:
            content, script = (
                config_apply.read_workspace_configuration(root)
            )

            toolchain = (
                config_apply.inspect_toolchain_context(
                    toolchain_id
                )
            )

            if toolchain.get("profile_resolved") is not True:
                raise ValueError(
                    "Toolchain profile not resolved."
                )

            compression = (
                snapshot.build.upx_enabled
                or "USE_COMPRESS" in toolchain["configured_flags"]
            )

            preview = preview_nitro_configuration(
                content,
                script,
                selection,
                use_compress=compression,
            )

    result = config_apply.apply_configuration(
        build_id,
        preview["changes"],
        backup_dir=Path(config.BACKUP_DIR) / "configuration",
        expected_sha256=preview["expected_sha256"],
        expected_rules_sha256=preview["expected_rules_sha256"],
        expected_recipe_sha256=toolchain["recipe_sha256"],
        expected_candidate_sha256=(
            preview["expected_candidate_sha256"]
        ),
        use_compress=compression,
        **access,
    )

    if result.get("successful") is not True:
        raise ValueError("Nitro configuration application failed.")

    if result.get("candidate_sha256") != (
        preview["expected_candidate_sha256"]
    ):
        raise ValueError("Nitro configuration checksum mismatch.")

    if result.get("workspace_modified") is True:
        if (
            result.get("backup_verified") is not True
            or result.get("recovery_completed") is not True
            or result.get("recovery_required") is not False
        ):
            raise ValueError(
                "Nitro configuration transaction incomplete."
            )

    return result
