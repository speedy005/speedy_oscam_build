"""Store validated S3 preferences without executing build actions."""

from dataclasses import asdict

from app.services import language_manager
from app.services.nitro_settings import (
    NitroBuildSettings,
    settings_schema,
    validate_general_settings,
    validate_feature_selection,
)

_STORAGE_KEY = "nitro_build_preferences"
_LEGACY_STORAGE_KEY = "s3_build_preferences"

_LEGACY_GENERAL_KEYS = {
    "S3_UPDATE_CHECK": "SPEEDY_UPDATE_CHECK",
    "S3_URL_CHECK": "SPEEDY_URL_CHECK",
}


def migrate_legacy_preferences(payload):
    """Validate and translate the original preference format."""
    from copy import deepcopy

    if type(payload) is not dict:
        raise ValueError("Invalid legacy preferences")

    migrated = deepcopy(payload)
    general = migrated.get("general")

    if type(general) is not dict:
        raise ValueError("Invalid legacy general preferences")

    for old, new in _LEGACY_GENERAL_KEYS.items():
        if old not in general or new in general:
            raise ValueError(
                "Invalid or ambiguous legacy preference keys"
            )

        general[new] = general.pop(old)

    return validate_preferences(migrated)


def legacy_preferences_view(payload):
    """Expose the original API representation without data loss."""
    from copy import deepcopy

    result = deepcopy(validate_preferences(payload))

    for old, new in _LEGACY_GENERAL_KEYS.items():
        result["general"][old] = result["general"].pop(new)

    return result


def _resolve_stored_preferences(settings):
    """Read both storage generations without modifying either."""
    has_new = _STORAGE_KEY in settings
    has_old = _LEGACY_STORAGE_KEY in settings

    if not has_new and not has_old:
        return None

    try:
        current = (
            validate_preferences(settings[_STORAGE_KEY])
            if has_new else None
        )

        legacy = (
            migrate_legacy_preferences(
                settings[_LEGACY_STORAGE_KEY]
            )
            if has_old else None
        )

        if has_new and has_old and current != legacy:
            raise ValueError(
                "Conflicting Nitro and legacy preferences"
            )

        return current if has_new else legacy

    except ValueError as exc:
        raise RuntimeError(
            "Invalid or conflicting stored Nitro preferences"
        ) from exc



def default_preferences():
    schema = settings_schema()

    return {
        "schema_version": 1,
        "build": asdict(NitroBuildSettings()),
        "general": schema["general"],
        "features": None,
    }


def validate_preferences(payload):
    if type(payload) is not dict:
        raise ValueError("Invalid preferences object")

    if set(payload) != {
        "schema_version",
        "build",
        "general",
        "features",
    }:
        raise ValueError("Invalid preferences keys")

    if (
        type(payload["schema_version"]) is not int
        or payload["schema_version"] != 1
    ):
        raise ValueError("Unsupported preferences schema")

    build = payload["build"]

    if type(build) is not dict:
        raise ValueError("Invalid build preferences")

    if set(build) != {
        "upx_enabled",
        "upx_level",
        "compiler_option",
        "max_cpus",
    }:
        raise ValueError("Invalid build preference keys")

    validated_build = NitroBuildSettings(**build)

    general = validate_general_settings(
        payload["general"]
    )

    features = payload["features"]

    if features is not None:
        features = validate_feature_selection(features)

    return {
        "schema_version": 1,
        "build": asdict(validated_build),
        "general": general,
        "features": features,
    }


def get_nitro_preferences():
    with language_manager._lock:
        settings = language_manager._read_settings()
        resolved = _resolve_stored_preferences(settings)

        if resolved is None:
            return default_preferences()

        return resolved


def set_nitro_preferences(payload):
    validated = validate_preferences(payload)

    with language_manager._lock:
        settings = language_manager._read_settings()
        _resolve_stored_preferences(settings)
        settings[_STORAGE_KEY] = validated
        settings.pop(_LEGACY_STORAGE_KEY, None)
        language_manager._write_settings(settings)

    return validated


def snapshot_nitro_build_settings():
    with language_manager._lock:
        settings = language_manager._read_settings()
        resolved = _resolve_stored_preferences(settings)

        if resolved is None:
            return None

        return NitroBuildSettings(**resolved["build"])


from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class NitroPreferenceSnapshot:
    """Immutable preferences captured at build admission."""

    build: NitroBuildSettings
    general: tuple
    features: tuple | None

    @classmethod
    def from_preferences(cls, payload):
        validated = validate_preferences(payload)
        features = validated["features"]

        return cls(
            build=NitroBuildSettings(**validated["build"]),
            general=tuple(sorted(validated["general"].items())),
            features=(
                None if features is None else
                tuple(
                    (group, tuple(names))
                    for group, names in sorted(features.items())
                )
            ),
        )

    def general_values(self):
        return dict(self.general)

    def feature_values(self):
        if self.features is None:
            return None

        return {
            group: list(names)
            for group, names in self.features
        }

    def publication_options(self):
        values = self.general_values()

        return {
            "keep_debug": not bool(
                values["delete_oscamdebugbinary"]
            ),
            "keep_list_smargo": bool(
                values["SAVE_LISTSMARGO"]
            ),
            "archive_binary": bool(
                values["USE_TARGZ"]
            ),
        }

    def buildcmd_enabled(self):
        return bool(
            self.general_values()["CREATE_BUILDCMD_FILE"]
        )

    def verbose_enabled(self):
        return bool(self.general_values()["USE_VERBOSE"])

    def qemu_options(self):
        values = self.general_values()

        return {
            "enabled": bool(values["POSTBUILD_QEMU_TEST"]),
            "timeout": values["POSTBUILD_QEMU_TIMEOUT"],
            "parameters": values["POSTBUILD_QEMU_PARAM"],
            "expected_output": values["POSTBUILD_QEMU_EXPECT"],
        }


def snapshot_nitro_preferences():
    with language_manager._lock:
        settings = language_manager._read_settings()
        resolved = _resolve_stored_preferences(settings)

        if resolved is None:
            return None

        return NitroPreferenceSnapshot.from_preferences(
            resolved
        )
