"""Static OSCam module and library requirements."""

import re

from .config_editor import (
    ConfigEditorError,
    inspect_configuration,
)


FLAG_PATTERN = re.compile(r"USE_[A-Z0-9_]+")


EXTERNAL_LIBRARIES = {
    "USE_SSL": ("libssl", "libcrypto"),
    "USE_LIBCRYPTO": ("libcrypto",),
    "USE_LIBUSB": ("libusb-1.0",),
    "USE_PCSC": ("libpcsclite",),
    "USE_LIBDVBCSA": ("libdvbcsa",),
}


MODULE_REQUIREMENTS = {
    "MODULE_STREAMRELAY": ("USE_LIBDVBCSA",),
    "WITH_SIGNING": ("USE_SSL", "USE_LIBCRYPTO"),
    "CARDREADER_STAPI": ("USE_STAPI",),
    "CARDREADER_STAPI5": ("USE_STAPI5",),
}


def inspect_library_requirements(
    content,
    configured_flags=(),
):
    if not isinstance(
        configured_flags,
        (tuple, list, set, frozenset),
    ):
        raise ConfigEditorError("Invalid build flags.")

    if len(configured_flags) > 512:
        raise ConfigEditorError("Too many build flags.")

    for flag in configured_flags:
        if (
            not isinstance(flag, str)
            or not FLAG_PATTERN.fullmatch(flag)
        ):
            raise ConfigEditorError(
                "Invalid build flag."
            )

    configuration = inspect_configuration(content)

    enabled = {
        option["name"]
        for option in configuration["options"]
        if option["enabled"]
    }

    configured = set(configured_flags)
    required = set()

    reasons = {}

    for module, flags in MODULE_REQUIREMENTS.items():
        if module not in enabled:
            continue

        for flag in flags:
            required.add(flag)
            reasons.setdefault(flag, []).append(module)

    if "USE_SSL" in configured:
        required.add("USE_LIBCRYPTO")
        reasons.setdefault(
            "USE_LIBCRYPTO", []
        ).append("USE_SSL")

    effective = configured | required

    external = {
        library
        for flag in effective
        for library in EXTERNAL_LIBRARIES.get(flag, ())
    }

    internal = set()

    def any_enabled(*names):
        return bool(enabled.intersection(names))

    crypto = "USE_LIBCRYPTO" in effective

    if any_enabled(
        "MODULE_GBOX",
        "WITH_COMPRESS_WEBIF",
    ):
        internal.add("MINILZO")

    if not crypto:
        internal.add("AES")

    if any_enabled("MODULE_CCCAM"):
        internal.add("RC6")

        if not crypto:
            internal.add("SHA1")

    if any_enabled(
        "READER_DRE",
        "MODULE_SCAM",
        "READER_VIACCESS",
        "READER_NAGRA",
        "READER_NAGRA_MERLIN",
        "READER_VIDEOGUARD",
        "READER_CONAX",
        "READER_TONGFANG",
    ):
        internal.add("DES")

    if any_enabled(
        "MODULE_CCCAM",
        "READER_NAGRA",
        "READER_NAGRA_MERLIN",
        "READER_SECA",
    ):
        internal.add("IDEA")

    if not crypto and any_enabled(
        "READER_CONAX",
        "READER_CRYPTOWORKS",
        "READER_NAGRA",
        "READER_NAGRA_MERLIN",
    ):
        internal.add("BIGNUM")

    if any_enabled("READER_NAGRA_MERLIN"):
        internal.update(("MDC2", "FAST_AES"))

    if any_enabled(
        "READER_NAGRA_MERLIN",
        "WITH_SIGNING",
    ):
        internal.add("SHA256")

    derived = set()

    if "USE_LIBUSB" in effective:
        derived.add("CARDREADER_SMART")

    if "USE_PCSC" in effective:
        derived.add("CARDREADER_PCSC")

    if any_enabled(
        "READER_NAGRA",
        "READER_NAGRA_MERLIN",
    ):
        derived.add("READER_NAGRA_COMMON")

    if any_enabled("CARDREADER_INTERNAL"):
        internal_readers = {
            "USE_AZBOX": "AZBOX",
            "USE_COOLAPI": "COOLAPI",
            "USE_SU980": "COOLAPI",
            "USE_COOLAPI2": "COOLAPI2",
            "USE_AMSMC": "AMSMC",
        }

        selected = {
            reader
            for flag, reader in internal_readers.items()
            if flag in effective
        }

        if not selected:
            selected.add("SCI")

        derived.update(
            "CARDREADER_INTERNAL_" + reader
            for reader in selected
        )

    return {
        "configuration_sha256": configuration["sha256"],
        "configured_flags": sorted(configured),
        "required_flags": sorted(required),
        "additional_flags": sorted(required - configured),
        "planned_flags": sorted(effective),
        "flag_reasons": {
            flag: sorted(set(values))
            for flag, values in sorted(reasons.items())
        },
        "external_libraries": sorted(external),
        "internal_libraries": sorted(internal),
        "derived_modules": sorted(derived),
        "ambiguous_options": configuration["ambiguous"],
        "conditional_options_evaluated": False,
        "toolchain_verified": False,
        "library_availability_verified": False,
        "rules_complete": False,
        "workspace_modified": False,
    }
