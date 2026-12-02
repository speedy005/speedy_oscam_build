"""Read existing Nitro build logs without executing commands."""

from dataclasses import dataclass, field
import re

from .settings import BuildInfoError


MAX_LOG_BYTES = 32 * 1024 * 1024

ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

VERSION_PATTERN = re.compile(
    r"OSCam Ver\.:\s*(\S+)"
    r"\s+sha:\s*([0-9a-fA-F]{7,64})"
    r"\s+target:\s*(\S+)"
)

SETTING_PATTERN = re.compile(
    r"^\|\s*([A-Za-z_][A-Za-z0-9_]*)"
    r"\s*=\s*(.*?)\s*$"
)

CONFIG_PATTERN = re.compile(
    r"^\|\s*(Addons|Protocols|Readers|CardRdrs|"
    r"Compiler|Signing|Config|Binary|Build Date)"
    r"\s*:\s*(.*?)\s*$"
)

TIME_PATTERN = re.compile(
    r"TIME\s*>\s*\[\s*"
    r"(?:(\d+)\s*hour(?:\(s\)|s)?\s*)?"
    r"(?:(\d+)\s*min(?:\(s\)|s)?\s*)?"
    r"(?:(\d+)\s*sec(?:\(s\)|s)?\s*)?"
    r"\]"
)

PHASE_PATTERN = re.compile(
    r"^(HOSTCC|GEN|WIKI|CC|CONF|BUILD|"
    r"LINK|SIGN|STRIP|UPX)\s+(.+)$"
)


@dataclass(frozen=True)
class NitroBuildReport:
    version: str = ""
    commit: str = ""
    target: str = ""
    build_date: str = ""
    settings: dict[str, str] = field(
        default_factory=dict
    )
    configuration: dict[str, str] = field(
        default_factory=dict
    )
    phases: tuple[tuple[str, str], ...] = ()
    duration_seconds: int | None = None
    archives: tuple[str, ...] = ()
    verified_signatures: int = 0
    debug_deleted: bool = False
    wiki_update_reported: bool = False

    @property
    def compiler_flags(self):
        return self.settings.get("CC_OPTS", "")

    @property
    def linker_libraries(self):
        return tuple(
            token[2:]
            for token in self.settings.get(
                "LIBS", ""
            ).split()
            if token.startswith("-l")
            and len(token) > 2
        )

    @property
    def addons(self):
        return tuple(
            self.configuration.get(
                "Addons", ""
            ).split()
        )

    @property
    def neon_configured(self):
        return "WITH_ARM_NEON" in self.addons

    @property
    def compiled_files(self):
        return tuple(
            value for phase, value in self.phases
            if phase == "CC"
        )

    @property
    def compiler_version(self):
        compiler = self.configuration.get(
            "Compiler", ""
        )

        match = re.search(
            r"\)\s+(\d+\.\d+(?:\.\d+)?)"
            r"(?:,|$)",
            compiler,
        )

        return match.group(1) if match else ""

    @property
    def target_openssl(self):
        compiler = self.configuration.get(
            "Compiler", ""
        )

        match = re.search(
            r"\bOpenSSL\s+(\S+)", compiler
        )

        return match.group(1) if match else ""

    @property
    def signing_openssl(self):
        signing = self.configuration.get(
            "Signing", ""
        )

        match = re.search(
            r"\bOpenSSL\s+(\S+)", signing
        )

        return match.group(1) if match else ""


def parse_nitro_build_log(text):
    if not isinstance(text, str):
        raise BuildInfoError("Invalid S3 log")

    if (
        len(text) > MAX_LOG_BYTES
        or "\x00" in text
    ):
        raise BuildInfoError("Invalid S3 log size or content")

    text = ANSI_ESCAPE.sub("", text)

    version = ""
    commit = ""
    target = ""
    settings = {}
    configuration = {}
    phases = []
    archives = []
    duration = None
    verified = 0
    debug_deleted = False
    wiki_update = False
    previous_line = ""

    for raw_line in text.splitlines():
        line = raw_line.strip()

        if "Updating git submodule 'wiki'" in line:
            wiki_update = True

        match = VERSION_PATTERN.search(line)

        if match:
            identity = match.groups()

            if version:
                raise BuildInfoError(
                    "Multiple Nitro build headers"
                )

            version, commit, target = identity

        match = SETTING_PATTERN.fullmatch(line)

        if match:
            key, value = match.groups()

            if key in settings and settings[key] != value:
                raise BuildInfoError(
                    f"Conflicting S3 setting: {key}"
                )

            settings[key] = value

        match = CONFIG_PATTERN.fullmatch(line)

        if match and match.group(2).strip():
            key, value = match.groups()

            if (
                key in configuration
                and configuration[key] != value
            ):
                raise BuildInfoError(
                    f"Conflicting Nitro configuration: {key}"
                )

            configuration[key] = value

        match = PHASE_PATTERN.fullmatch(line)

        if match:
            phase, value = match.groups()
            phases.append((phase, value))

            if phase == "SIGN" and "Verified OK" in value:
                verified += 1

        match = TIME_PATTERN.search(line)

        if match and any(match.groups()):
            hours, minutes, seconds = (
                int(value or 0)
                for value in match.groups()
            )

            duration = (
                hours * 3600
                + minutes * 60
                + seconds
            )

        if (
            line.startswith(("lösche ", "delete "))
            and line.endswith(".debug")
        ):
            debug_deleted = True

        if (
            line == "created"
            and previous_line.endswith(
                (".tar.gz", ".tar.xz", ".zip")
            )
            and previous_line not in archives
        ):
            archives.append(previous_line)

        if line:
            previous_line = line

    return NitroBuildReport(
        version=version,
        commit=commit,
        target=target,
        build_date=configuration.get("Build Date", ""),
        settings=settings,
        configuration=configuration,
        phases=tuple(phases),
        duration_seconds=duration,
        archives=tuple(archives),
        verified_signatures=verified,
        debug_deleted=debug_deleted,
        wiki_update_reported=wiki_update,
    )
