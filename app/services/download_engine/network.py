"""Shared network security for independent downloads."""

from dataclasses import dataclass
from ipaddress import ip_address, ip_network
from typing import Callable, Iterable
from urllib.parse import urlsplit


BLOCKED_IPV6_NETWORKS = tuple(
    ip_network(network)
    for network in (
        "2002::/16",
        "2001::/32",
        "64:ff9b::/96",
        "64:ff9b:1::/48",
    )
)


class DownloadSecurityError(ValueError):
    """Unsafe patch download destination."""


@dataclass(frozen=True)
class DownloadTarget:
    url: str
    hostname: str
    port: int
    addresses: tuple[str, ...]


def validate_public_address(address: str) -> str:
    """Accept only globally routable unicast addresses."""

    if "%" in address:
        raise DownloadSecurityError(
            "Scoped IP address rejected."
        )

    try:
        parsed = ip_address(address)
    except ValueError as exc:
        raise DownloadSecurityError(
            "Invalid IP address."
        ) from exc

    if parsed.version == 6 and any(
        parsed in network
        for network in BLOCKED_IPV6_NETWORKS
    ):
        raise DownloadSecurityError(
            "IPv6 transition network rejected."
        )

    mapped = getattr(parsed, "ipv4_mapped", None)

    if mapped is not None:
        parsed = mapped

    if (
        not parsed.is_global
        or parsed.is_multicast
        or parsed.is_reserved
        or parsed.is_loopback
        or parsed.is_link_local
        or parsed.is_unspecified
        or parsed.is_private
        or getattr(parsed, "is_site_local", False)
    ):
        raise DownloadSecurityError(
            "Non-public network address rejected."
        )

    return str(parsed)


def prepare_download_target(
    url: str,
    *,
    resolver: Callable[
        [str, int], Iterable[str]
    ],
    allow_http: bool = False,
) -> DownloadTarget:
    """Validate a destination using an injected resolver."""

    if (
        not url
        or "\\" in url
        or any(
            char.isspace() or ord(char) < 32
            or ord(char) == 127
            for char in url
        )
    ):
        raise DownloadSecurityError(
            "Invalid download URL."
        )

    try:
        parts = urlsplit(url)
        hostname = parts.hostname
        port = parts.port

        allowed = (
            ("https", "http")
            if allow_http
            else ("https",)
        )

        if (
            parts.scheme not in allowed
            or not hostname
            or parts.username is not None
            or parts.password is not None
            or "#" in url
            or "%" in hostname
            or port == 0
        ):
            raise DownloadSecurityError(
                "Unsafe download URL."
            )

    except ValueError as exc:
        raise DownloadSecurityError(
            "Unsafe download URL."
        ) from exc

    hostname = hostname.rstrip(".").lower()

    if (
        not hostname
        or hostname == "localhost"
        or hostname.endswith(".localhost")
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    ):
        raise DownloadSecurityError(
            "Local hostname rejected."
        )

    default_port = (
        443 if parts.scheme == "https" else 80
    )

    if port is not None and port != default_port:
        raise DownloadSecurityError(
            "Non-standard download port rejected."
        )

    port = default_port

    try:
        literal = ip_address(hostname)
    except ValueError:
        literal = None

    if literal is not None:
        addresses = (
            validate_public_address(hostname),
        )
    else:
        if "." not in hostname:
            raise DownloadSecurityError(
                "Unqualified hostname rejected."
            )

        resolved = []

        try:
            for address in resolver(hostname, port):
                if len(resolved) >= 64:
                    raise DownloadSecurityError(
                        "Too many resolved addresses."
                    )

                resolved.append(
                    validate_public_address(address)
                )

        except OSError as exc:
            raise DownloadSecurityError(
                "Hostname resolution failed."
            ) from exc

        addresses = tuple(dict.fromkeys(resolved))

        if not addresses:
            raise DownloadSecurityError(
                "No resolved network addresses."
            )

    return DownloadTarget(
        url=url,
        hostname=hostname,
        port=port,
        addresses=addresses,
    )
