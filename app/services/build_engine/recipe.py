"""Generate OSCam make arguments without executing a build."""

import re
import os
import shutil
from pathlib import Path

from app.services.build_engine.config_libraries import (
    inspect_library_requirements,
)
from app.services.build_engine.config_options import (
    parse_enabled_options,
)
from app.core.config import TOOLCHAIN_DIR
from app.services.toolchain_catalog import list_toolchains
from app.services.nitro_settings import NitroBuildSettings


_PREFIX_PATTERN = re.compile(r"^[A-Za-z0-9_.+-]+-$")
_USE_PATTERN = re.compile(r"^USE_[A-Z0-9_]+$")


def create_build_recipe(
    toolchain_id: str,
    *,
    binary_name: str | None = None,
    configuration: str | None = None,
    nitro_settings: NitroBuildSettings | None = None,
    verbose: bool | None = None,
) -> list[str]:
    """Return a deterministic OSCam make command for a catalog toolchain."""
    if (
        not isinstance(toolchain_id, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", toolchain_id)
        or toolchain_id in {".", ".."}
    ):
        raise ValueError("Ungültige Toolchain-ID.")

    item = next(
        (entry for entry in list_toolchains() if entry["id"] == toolchain_id),
        None,
    )
    if item is None:
        raise ValueError(f"Unbekannte Toolchain: {toolchain_id}")

    prefix = item["compiler"].strip()
    if not _PREFIX_PATTERN.fullmatch(prefix):
        raise ValueError("Ungültiger Compiler-Präfix.")

    root = TOOLCHAIN_DIR / toolchain_id
    bin_dir = root / "bin"

    command = [
        "make",
        "all",
        f"CROSS={prefix}",
        f"CROSS_DIR={bin_dir}/",
    ]

    if binary_name is not None:
        if (
            not isinstance(binary_name, str)
            or not re.fullmatch(
                r"oscam-[A-Za-z0-9_.+@-]{1,200}",
                binary_name,
            )
            or binary_name in {".", ".."}
        ):
            raise ValueError("Ungültiger OSCam-Binärdateiname.")
        command.append(f"OSCAM_BIN={binary_name}")

    config_dir = item["default_config_dir"].strip()
    if config_dir:
        if not config_dir.startswith("/") or ".." in Path(config_dir).parts:
            raise ValueError("Ungültiger OSCam-Konfigurationspfad.")
        command.append(f"CONF_DIR={config_dir}")

    use_flags = (
        item["default_use"].split()
        + item["extra_use"].split()
    )
    if configuration is not None:
        if not isinstance(configuration, str):
            raise ValueError("Ungültige Build-Konfiguration.")

        requirements = inspect_library_requirements(
            configuration,
            configured_flags=[
                flag for flag in use_flags
                if _USE_PATTERN.fullmatch(flag)
            ],
        )

        for flag in requirements["additional_flags"]:
            if not _USE_PATTERN.fullmatch(flag):
                raise ValueError("Ungültiges Bibliotheksflag.")
            if flag not in use_flags:
                use_flags.append(flag)

    for flag in dict.fromkeys(use_flags):
        if _USE_PATTERN.fullmatch(flag):
            command.append(f"{flag}=1")
        elif flag in {"LIB_RT=", "LIB_PTHREAD="}:
            command.append(flag)
        else:
            raise ValueError(f"Ungültiges USE-Flag: {flag}")

    for field, make_variable in (
        ("extra_cc", "EXTRA_CC_OPTS"),
        ("extra_c", "EXTRA_CFLAGS"),
        ("extra_ld", "EXTRA_LDFLAGS"),
    ):
        value = item[field].strip()
        if value:
            if (
                any(ord(char) < 32 or ord(char) == 127 for char in value)
                or "$" in value
                or "#" in value
                or "\\" in value
            ):
                raise ValueError(
                    f"Ungültige zusätzliche Buildflags: {field}"
                )
            command.append(f"{make_variable}={value}")

    if configuration is not None:
        enabled = parse_enabled_options(configuration)

        if "WITH_SIGNING" in enabled:
            openssl = shutil.which("openssl")

            if not openssl:
                raise ValueError(
                    "Signierung aktiviert, aber OpenSSL fehlt."
                )

            executable = Path(openssl).resolve(strict=True)

            if (
                not executable.is_file()
                or not os.access(executable, os.X_OK)
            ):
                raise ValueError(
                    "OpenSSL ist nicht ausfuehrbar."
                )

    if nitro_settings is not None:
        command = apply_nitro_build_settings(
            command,
            nitro_settings,
        )

    if verbose is not None:
        command = apply_verbose_setting(command, verbose)

    # Use already prepared local submodule contents.
    # Do not invoke the automatic submodules target.
    command.append("--old-file=submodules")

    return command


def apply_verbose_setting(
    command: list[str],
    enabled: bool,
) -> list[str]:
    """Apply the original S3 verbose make option."""
    if type(enabled) is not bool:
        raise ValueError("Invalid verbose setting")

    if (
        type(command) is not list
        or not command
        or command[0] != "make"
        or any(type(arg) is not str for arg in command)
    ):
        raise ValueError("Invalid build recipe")

    result = [
        argument for argument in command
        if argument.partition("=")[0] != "V"
    ]

    if enabled:
        result.append("V=1")

    return result


def apply_nitro_build_settings(
    command: list[str],
    settings: NitroBuildSettings,
    *,
    available_cpus: int | None = None,
) -> list[str]:
    """Apply validated S3 options without executing any command."""

    if type(settings) is not NitroBuildSettings:
        raise ValueError("Invalid Nitro build settings")

    if (
        type(command) is not list
        or not command
        or command[0] != "make"
        or any(type(arg) is not str for arg in command)
    ):
        raise ValueError("Invalid build recipe")

    if available_cpus is None:
        available_cpus = os.process_cpu_count() or 1

    jobs = settings.effective_cpus(available_cpus)

    controlled = {
        "CC_OPTS",
        "USE_COMPRESS",
        "COMP_LEVEL",
    }

    result = ["make", f"-j{jobs}"]

    for argument in command[1:]:
        key = argument.partition("=")[0]

        if key in controlled:
            continue

        if (
            argument.startswith("-j")
            or argument.startswith("--jobs")
        ):
            raise ValueError("Conflicting parallel build option")

        result.append(argument)

    result.append(
        f"CC_OPTS={settings.compiler_option}"
    )

    if settings.upx_enabled:
        result.extend([
            "USE_COMPRESS=1",
            f"COMP_LEVEL={settings.upx_level}",
        ])
    else:
        # GNU make ifdef treats a nonempty zero as enabled.
        result.append("USE_COMPRESS=")

    return result


def require_local_wiki(workspace_fd: int, configuration: str) -> None:
    """Require existing local wiki files without fetching submodules."""
    import stat

    if "WEBIF_WIKI" not in parse_enabled_options(configuration):
        return

    opened = []

    try:
        parent = workspace_fd

        for name in ("wiki", "pages", "configuration"):
            parent = os.open(
                name,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=parent,
            )
            opened.append(parent)

        found = False

        for name in os.listdir(parent):
            if not name.endswith(".md"):
                continue

            info = os.stat(
                name,
                dir_fd=parent,
                follow_symlinks=False,
            )

            if not stat.S_ISREG(info.st_mode):
                raise ValueError(
                    "Ungueltige lokale Wiki-Datei."
                )

            if info.st_size > 0:
                found = True

        if not found:
            raise ValueError(
                "WEBIF_WIKI aktiviert, aber lokale "
                "Markdown-Dateien fehlen."
            )

    except OSError as exc:
        raise ValueError(
            "WEBIF_WIKI aktiviert, aber lokales "
            "Wiki-Verzeichnis fehlt oder ist ungueltig."
        ) from exc

    finally:
        for fd in reversed(opened):
            os.close(fd)


def require_local_signing_certificates(
    workspace_fd: int,
    configuration: str,
) -> None:
    """Check local signing files without reading private key contents."""
    import stat

    if "WITH_SIGNING" not in parse_enabled_options(configuration):
        return

    try:
        cert_fd = os.open(
            "certs",
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            dir_fd=workspace_fd,
        )
    except OSError as exc:
        raise ValueError(
            "Signierung aktiviert, aber Zertifikatsverzeichnis fehlt "
            "oder ist ungueltig."
        ) from exc

    try:
        for name in ("certificate.crt", "private.key"):
            try:
                fd = os.open(
                    name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=cert_fd,
                )
            except OSError as exc:
                raise ValueError(
                    "Signierungsdatei fehlt oder ist ungueltig: "
                    + name
                ) from exc

            try:
                info = os.fstat(fd)

                if (
                    not stat.S_ISREG(info.st_mode)
                    or not 0 < info.st_size <= 1024 * 1024
                ):
                    raise ValueError(
                        "Ungueltige Signierungsdatei: " + name
                    )

                if name == "private.key":
                    if (
                        info.st_uid != os.geteuid()
                        or info.st_mode & 0o077
                        or info.st_nlink != 1
                    ):
                        raise ValueError(
                            "Privater Schluessel nicht ausreichend "
                            "geschuetzt."
                        )
            finally:
                os.close(fd)
    finally:
        os.close(cert_fd)
