"""Resolve S3 WebIf preferences without modifying workspaces."""

from app.services.nitro_preferences import (
    NitroPreferenceSnapshot,
    snapshot_nitro_preferences,
)


def resolve_webif_setting(
    requested: bool | None = None,
    *,
    legacy_default: bool = False,
) -> bool:
    """Preserve explicit choices and existing legacy defaults."""

    if type(legacy_default) is not bool:
        raise ValueError("Invalid legacy WebIf default.")

    if requested is not None:
        if type(requested) is not bool:
            raise ValueError("Invalid WebIf option.")

        return requested

    snapshot = snapshot_nitro_preferences()

    return resolve_snapshot_webif(
        snapshot,
        legacy_default=legacy_default,
    )


def resolve_snapshot_webif(
    snapshot: NitroPreferenceSnapshot | None,
    *,
    legacy_default: bool = False,
) -> bool:
    """Resolve an already captured immutable preference snapshot."""

    if type(legacy_default) is not bool:
        raise ValueError("Invalid legacy WebIf default.")

    if snapshot is None:
        return legacy_default

    if type(snapshot) is not NitroPreferenceSnapshot:
        raise ValueError("Invalid S3 preference snapshot.")

    value = snapshot.general_values()["PATCH_WEBIF"]

    if type(value) is not int or value not in (0, 1):
        raise ValueError("Invalid PATCH_WEBIF setting.")

    return value == 1
