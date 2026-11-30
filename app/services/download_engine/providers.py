"""Explicit download provider authorization."""

import re

from dataclasses import dataclass
from urllib.parse import urlsplit

from .response import DownloadTransportError


class ProviderPolicyError(DownloadTransportError):
    pass


HOST_PATTERN = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
)


def validate_hostname(host):
    if (
        not isinstance(host, str)
        or not 0 < len(host) <= 253
        or host != host.lower()
    ):
        raise ProviderPolicyError(
            "Invalid provider hostname."
        )

    labels = host.split(".")

    if (
        len(labels) < 2
        or not all(
            HOST_PATTERN.fullmatch(label)
            for label in labels
        )
        or not labels[-1].isalpha()
    ):
        raise ProviderPolicyError(
            "Invalid provider hostname."
        )

    return host


@dataclass(frozen=True)
class ProviderPolicy:
    provider: str
    initial_hosts: tuple[str, ...]
    redirect_hosts: tuple[str, ...] = ()

    def __post_init__(self):
        if (
            not isinstance(self.provider, str)
            or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}",
                self.provider,
            )
        ):
            raise ProviderPolicyError(
                "Invalid provider ID."
            )

        for hosts in (
            self.initial_hosts,
            self.redirect_hosts,
        ):
            if (
                not isinstance(hosts, tuple)
                or len(hosts) > 64
            ):
                raise ProviderPolicyError(
                    "Invalid provider host list."
                )

            for host in hosts:
                validate_hostname(host)

            if len(set(hosts)) != len(hosts):
                raise ProviderPolicyError(
                    "Duplicate provider hostname."
                )

        if not self.initial_hosts:
            raise ProviderPolicyError(
                "Missing initial provider hosts."
            )

    def authorize(self, url, *, redirect=False):
        if type(redirect) is not bool:
            raise ProviderPolicyError(
                "Invalid redirect flag."
            )

        if (
            not isinstance(url, str)
            or not url
            or len(url) > 16384
            or "\\" in url
            or "#" in url
            or any(
                c.isspace()
                or ord(c) < 32
                or ord(c) == 127
                for c in url
            )
        ):
            raise ProviderPolicyError(
                "Invalid provider URL."
            )

        try:
            parsed = urlsplit(url)
            host = parsed.hostname
            port = parsed.port
        except ValueError as exc:
            raise ProviderPolicyError(
                "Invalid provider URL."
            ) from exc

        if (
            parsed.scheme != "https"
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or port not in (None, 443)
        ):
            raise ProviderPolicyError(
                "Unsafe provider URL."
            )

        validate_hostname(host)

        allowed = self.initial_hosts

        if redirect:
            allowed += self.redirect_hosts

        if host not in allowed:
            raise ProviderPolicyError(
                f"Provider hostname not authorized: {host}"
            )

        return host


def select_provider_policy(provider, policies):
    matches = []

    for policy in policies:
        if not isinstance(policy, ProviderPolicy):
            raise ProviderPolicyError(
                "Invalid provider policy."
            )

        if policy.provider == provider:
            matches.append(policy)

    if len(matches) != 1:
        raise ProviderPolicyError(
            "Missing or ambiguous provider policy."
        )

    return matches[0]
