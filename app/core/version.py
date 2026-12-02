"""Central standalone application version metadata."""

import re
from pathlib import Path
from zipimport import zipimporter
from zipfile import ZipFile

PROJECT_ROOT = Path(__file__).resolve().parents[2]
VERSION_FILE = PROJECT_ROOT / "VERSION"

APP_NAME = "Speedy OSCam Build"
RELEASE_REPOSITORY = "speedy005/speedy_oscam_build"
RELEASE_CHANNEL = "stable"

_VERSION_PATTERN = re.compile(
    r"(0|[1-9][0-9]{0,8})"
    r"[.](0|[1-9][0-9]{0,8})"
    r"[.](0|[1-9][0-9]{0,8})"
)


def parse_version(value: str) -> tuple[int, int, int]:
    """Validate and parse a stable release version."""
    if not isinstance(value, str):
        raise ValueError("Version must be a string.")

    match = _VERSION_PATTERN.fullmatch(value)

    if match is None:
        raise ValueError("Invalid stable release version.")

    return tuple(int(part) for part in match.groups())


def read_version(path: Path = VERSION_FILE) -> str:
    """Read the local version without network access."""
    if path == VERSION_FILE and isinstance(
        __loader__, zipimporter
    ):
        archive = Path(__loader__.archive).resolve()
        if archive != PROJECT_ROOT:
            raise ValueError("Invalid version archive location.")

        with ZipFile(archive, "r") as bundle:
            entries = [
                entry for entry in bundle.infolist()
                if entry.filename == "VERSION"
            ]

            if not entries:
                raise FileNotFoundError("VERSION")

            if len(entries) != 1 or entries[0].is_dir():
                raise ValueError("Invalid version archive entry.")

            if entries[0].file_size > 128:
                raise ValueError("Version file is too large.")

            with bundle.open(entries[0], "r") as stream:
                raw = stream.read(129)
    else:
        with path.open("rb") as stream:
            raw = stream.read(129)

    if len(raw) > 128:
        raise ValueError("Version file is too large.")

    value = raw.decode("ascii").removesuffix(chr(10))
    parse_version(value)

    return value


APP_VERSION = read_version()


def version_metadata() -> dict:
    """Return local application release metadata."""
    return {
        "name": APP_NAME,
        "version": APP_VERSION,
        "repository": RELEASE_REPOSITORY,
        "channel": RELEASE_CHANNEL,
    }
