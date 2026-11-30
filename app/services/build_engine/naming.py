"""Generate S3-compatible OSCam binary names without executing commands."""

import re
import platform


_SAFE = re.compile(r"[A-Za-z0-9_.+-]{1,80}\Z")

_SUFFIXES = (
    ("webif", "-webif"),
    ("gxapi", "-gxapi"),
    ("dvbapi", "-dvbapi"),
    ("ssl", "-ssl"),
    ("usb", "-usb"),
    ("pcsc", "-pcsc"),
    ("dvbcsa", "-dvbcsa"),
    ("stapi", "-stapi"),
    ("stapi5", "-stapi5"),
    ("emu", "-emu"),
    ("ipv6", "-ipv6"),
    ("icam", "-icam"),
    ("neon", "-neon"),
    ("upx", "-upx"),
    ("signed", "-signed"),
)


def generate_oscam_name(
    *,
    repository: str,
    revision: str,
    toolchain: str,
    commit: str | None = None,
    options: dict[str, bool] | None = None,
    backend: str | None = None,
    build_variant: str = "",
    profile_name: str | None = None,
) -> str:
    """Build a filename following the original S3 naming structure."""
    if not isinstance(repository, str) or (
        repository and not _SAFE.fullmatch(repository)
    ):
        raise ValueError("Ungültiger Wert für Repository.")

    for label, value in (
        ("Revision", revision),
        ("Toolchain", toolchain),
    ):
        if not isinstance(value, str) or not _SAFE.fullmatch(value):
            raise ValueError(f"Ungültiger Wert für {label}.")

    if commit is not None:
        if not re.fullmatch(r"[0-9a-fA-F]{8}", commit):
            raise ValueError("Ungültiger Git-Commit.")
        commit = commit.lower()

    version = f"oscam-{repository}{revision}"
    if commit:
        version += f"@{commit}"

    if profile_name is not None:
        if not isinstance(profile_name, str):
            raise ValueError("Ungültiger Profilname.")
        profile = profile_name.removesuffix(".conf")
        if not _SAFE.fullmatch(profile):
            raise ValueError("Ungültiger Profilname.")
        return f"{version}-{profile}"

    if toolchain == "native":
        architecture = f"{platform.system()}-{platform.machine()}"
    else:
        architecture = toolchain

    name = f"{version}-{architecture}"

    if backend is not None:
        if backend not in {"openssl", "mbedtls"}:
            raise ValueError("Ungültiges TLS-Backend.")
        name += f"-{backend}"

    enabled = options or {}
    if not isinstance(enabled, dict) or any(
        key not in dict(_SUFFIXES) or type(value) is not bool
        for key, value in enabled.items()
    ):
        raise ValueError("Ungültige OSCam-Buildoptionen.")

    if enabled.get("gxapi", False):
        enabled = {**enabled, "dvbapi": False}

    for key, suffix in _SUFFIXES:
        if enabled.get(key, False):
            name += suffix

    if build_variant:
        if not re.fullmatch(r"(?:-[A-Za-z0-9_.+]+)+", build_variant):
            raise ValueError("Ungültige Buildvariante.")
        name += build_variant

    return name
