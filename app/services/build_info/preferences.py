"""Persistent user preferences for build information."""

from dataclasses import dataclass, field
from enum import Enum
import re

from .settings import (
    BrandingSettings,
    BuildInfoError,
    PatchTiming,
)
from .metadata import validate_text


class BrandingTiming(str, Enum):
    CHECKOUT = "checkout"
    AFTER_REPO_PATCH = "after_repo_patch"
    BEFORE_BUILD = "before_build"
    MANUAL = "manual"


@dataclass(frozen=True)
class BrandingPreferences:
    branding: BrandingSettings = field(
        default_factory=BrandingSettings
    )

    timing: BrandingTiming = BrandingTiming.CHECKOUT

    enable_c: bool = True
    enable_html: bool = True
    include_commit: bool = True
    automatic_metadata: bool = True

    date_prefix: str = "am "
    color: str = "#0048ff"

    def __post_init__(self):
        if not isinstance(
            self.branding, BrandingSettings
        ):
            raise BuildInfoError(
                "Invalid branding settings"
            )

        if not isinstance(
            self.timing, BrandingTiming
        ):
            raise BuildInfoError(
                "Invalid branding timing"
            )

        for name in (
            "enable_c",
            "enable_html",
            "include_commit",
            "automatic_metadata",
        ):
            if type(getattr(self, name)) is not bool:
                raise BuildInfoError(
                    f"Invalid option: {name}"
                )

        validate_text(
            self.date_prefix, "date_prefix", 64
        )

        if (
            not isinstance(self.color, str)
            or re.fullmatch(
                r"#[0-9a-fA-F]{6}", self.color
            ) is None
        ):
            raise BuildInfoError("Invalid HTML color")

    def to_dict(self):
        return {
            "version": 1,
            "branding": self.branding.to_dict(),
            "timing": self.timing.value,
            "enable_c": self.enable_c,
            "enable_html": self.enable_html,
            "include_commit": self.include_commit,
            "automatic_metadata": self.automatic_metadata,
            "date_prefix": self.date_prefix,
            "color": self.color,
        }

    @classmethod
    def from_dict(cls, data):
        expected = {
            "version",
            "branding",
            "timing",
            "enable_c",
            "enable_html",
            "include_commit",
            "automatic_metadata",
            "date_prefix",
            "color",
        }

        if (
            not isinstance(data, dict)
            or set(data) != expected
            or type(data["version"]) is not int
            or data["version"] != 1
        ):
            raise BuildInfoError(
                "Invalid preferences structure"
            )

        try:
            branding = dict(data["branding"])

            branding["timing"] = PatchTiming(
                branding["timing"]
            )

            return cls(
                branding=BrandingSettings(**branding),
                timing=BrandingTiming(data["timing"]),
                enable_c=data["enable_c"],
                enable_html=data["enable_html"],
                include_commit=data["include_commit"],
                automatic_metadata=data["automatic_metadata"],
                date_prefix=data["date_prefix"],
                color=data["color"],
            )

        except (TypeError, ValueError, KeyError) as exc:
            raise BuildInfoError(
                "Invalid branding preferences"
            ) from exc

    @classmethod
    def from_legacy(cls, settings):
        if not isinstance(settings, BrandingSettings):
            raise BuildInfoError(
                "Invalid legacy settings"
            )

        return cls(
            branding=settings,
            timing=BrandingTiming(
                settings.timing.value
            ),
        )

    def transaction_options(self):
        return {
            "settings": self.branding,
            "enable_c": self.enable_c,
            "enable_html": self.enable_html,
            "include_commit": self.include_commit,
            "date_prefix": self.date_prefix,
            "color": self.color,
        }
