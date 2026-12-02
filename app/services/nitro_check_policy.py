"""Read-only policy for Nitro update and dependency checks.

This module performs no network operations, package installations,
release downloads or update transactions.
"""

from dataclasses import dataclass
from urllib.parse import urlsplit

from app.services.nitro_settings import (
    settings_schema,
    validate_general_settings,
)


@dataclass(frozen=True, slots=True)
class NitroCheckPolicy:
    update_check_enabled: bool
    url_check_timeout: int
    native_dvbcsa_enabled: bool

    def __post_init__(self):
        if type(self.update_check_enabled) is not bool:
            raise ValueError("Invalid update check setting")

        if type(self.native_dvbcsa_enabled) is not bool:
            raise ValueError("Invalid native library setting")

        if (
            type(self.url_check_timeout) is not int
            or self.url_check_timeout < 0
        ):
            raise ValueError("Invalid URL check timeout")

    @classmethod
    def from_general(cls, general):
        values = validate_general_settings(general)

        return cls(
            update_check_enabled=bool(
                values["SPEEDY_UPDATE_CHECK"]
            ),
            url_check_timeout=values[
                "SPEEDY_URL_CHECK"
            ],
            native_dvbcsa_enabled=bool(
                values["INSTALL_NATIVE_LIBDVBCSA"]
            ),
        )

    @classmethod
    def defaults(cls):
        return cls.from_general(
            settings_schema()["general"]
        )

    @property
    def url_check_enabled(self):
        return self.url_check_timeout > 0

    def url_check_decision(self, url):
        if not isinstance(url, str):
            raise ValueError("Invalid URL")

        if (
            not url
            or len(url) > 8192
            or any(
                ord(character) <= 32
                or ord(character) == 127
                for character in url
            )
        ):
            raise ValueError("Invalid URL")

        if not self.url_check_enabled:
            return "disabled"

        if "@" in url:
            return "skipped-at-sign"

        try:
            parsed = urlsplit(url)

            if (
                parsed.scheme.lower() != "https"
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.fragment
                or "\\" in url
            ):
                return "unsupported-url"

            port = parsed.port

            if port not in (None, 443):
                return "unsupported-url"

        except ValueError:
            return "unsupported-url"

        return "eligible"

    @staticmethod
    def classify_http_status(status):
        if (
            type(status) is not int
            or not 100 <= status <= 599
        ):
            raise ValueError("Invalid HTTP status")

        if status == 401:
            return "authentication-required"

        if 200 <= status < 300:
            return "reachable"

        if 300 <= status < 400:
            return "redirect-unverified"

        return "unreachable"

    def native_dvbcsa_decision(
        self,
        *,
        header_present,
        library_present,
    ):
        if (
            type(header_present) is not bool
            or type(library_present) is not bool
        ):
            raise ValueError("Invalid library evidence")

        if header_present and library_present:
            return "available"

        if not self.native_dvbcsa_enabled:
            return "skipped-by-setting"

        return "preparation-required"
