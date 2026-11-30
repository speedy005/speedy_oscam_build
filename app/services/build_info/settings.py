"""Speedy005 branding settings."""

from dataclasses import dataclass, asdict
from enum import Enum


SPEEDY005_REPOSITORY = (
    "https://github.com/speedy005/oscam-git"
)


class BuildInfoError(ValueError):
    pass


class PatchTiming(str, Enum):
    CHECKOUT = "checkout"
    AFTER_REPO_PATCH = "after_repo_patch"


class PatchStatus(str, Enum):
    PENDING = "pending"
    WAITING = "waiting"
    APPLIED = "applied"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(frozen=True)
class BrandingSettings:
    camname: str = "OSCam-Emu-Icam"
    c_build: str = "by speedy005"
    html_build: str = "- by speedy005"
    enabled: bool = True
    timing: PatchTiming = PatchTiming.CHECKOUT

    def __post_init__(self):
        for key in ("camname", "c_build", "html_build"):
            value = getattr(self, key)

            if not isinstance(value, str):
                raise BuildInfoError(f"Invalid {key}")

            if len(value) > 256:
                raise BuildInfoError(f"{key} is too long")

            if any(
                ord(char) < 32 or ord(char) == 127
                for char in value
            ):
                raise BuildInfoError(
                    f"Control characters in {key}"
                )

        if not self.camname.strip():
            raise BuildInfoError("CAM name is empty")

        if type(self.enabled) is not bool:
            raise BuildInfoError("Invalid enabled value")

        if not isinstance(self.timing, PatchTiming):
            raise BuildInfoError("Invalid patch timing")

    def to_dict(self):
        result = asdict(self)
        result["timing"] = self.timing.value
        return result


def is_speedy005_repository(url: str) -> bool:
    return url == SPEEDY005_REPOSITORY


def parse_branding_config(text: str) -> BrandingSettings:
    if not isinstance(text, str) or len(text) > 16384:
        raise BuildInfoError("Invalid branding configuration")

    values = {}

    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue

        key, separator, value = line.partition("=")

        if not separator:
            raise BuildInfoError("Invalid configuration line")

        if key not in {"camname", "c_build", "html_build"}:
            raise BuildInfoError(f"Unknown setting: {key}")

        if key in values:
            raise BuildInfoError(f"Duplicate setting: {key}")

        values[key] = value

    return BrandingSettings(**values)


def parse_patch_timing(text: str) -> PatchTiming:
    if not isinstance(text, str) or len(text) > 1024:
        raise BuildInfoError("Invalid patch configuration")

    if not text.strip():
        return PatchTiming.CHECKOUT

    key, separator, value = text.strip().partition("=")

    if key != "mode" or not separator:
        raise BuildInfoError("Invalid patch configuration")

    try:
        return PatchTiming(value)
    except ValueError as exc:
        raise BuildInfoError("Unknown patch timing") from exc
