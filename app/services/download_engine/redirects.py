"""Secure redirect handling for independent downloads."""

from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit
from .network import DownloadSecurityError

from .network import prepare_download_target
from .providers import ProviderPolicy
from .response import (
    DownloadResponse,
    DownloadTransportError,
)


MAX_REDIRECTS = 5

REDIRECT_CODES = frozenset({
    301, 302, 303, 307, 308,
})


@dataclass(frozen=True)
class ResolvedResponse:
    original_url: str
    final_url: str
    redirect_count: int
    response: DownloadResponse


def normalize_headers(headers):
    result = {}

    for key, value in headers.items():
        if not isinstance(key, str):
            raise DownloadTransportError(
                "Invalid header name."
            )

        if not isinstance(value, str):
            raise DownloadTransportError(
                "Invalid header value."
            )

        key = key.lower()

        if key in result:
            raise DownloadTransportError(
                "Duplicate response header."
            )

        result[key] = value

    return result


@contextmanager
def open_verified_response(
    url,
    *,
    resolver,
    transport,
    max_redirects=MAX_REDIRECTS,
    provider_policy=None,
    allow_http=False,
):
    """Open a validated HTTPS response.

    Every redirect is independently resolved
    and validated before connecting.
    """

    if (
        type(max_redirects) is not int
        or not 0 <= max_redirects <= MAX_REDIRECTS
    ):
        raise DownloadTransportError(
            "Invalid redirect limit."
        )

    if provider_policy is not None and not isinstance(
        provider_policy, ProviderPolicy
    ):
        raise DownloadTransportError(
            "Invalid provider policy."
        )

    if type(allow_http) is not bool:
        raise DownloadTransportError(
            "Invalid HTTP policy."
        )

    current_url = url
    visited = set()
    redirects = 0

    while True:
        if provider_policy is not None:
            provider_policy.authorize(
                current_url,
                redirect=redirects > 0,
            )

        if current_url in visited:
            raise DownloadTransportError(
                "Redirect loop detected."
            )

        visited.add(current_url)

        target = prepare_download_target(
            current_url,
            resolver=resolver,
            allow_http=allow_http,
        )

        response = transport(target)

        try:
            headers = normalize_headers(
                response.headers
            )

            if response.status in REDIRECT_CODES:
                if redirects >= max_redirects:
                    raise DownloadTransportError(
                        "Too many redirects."
                    )

                location = headers.get("location")

                if (
                    not location
                    or len(location) > 8192
                    or "\\" in location
                    or any(
                        c.isspace()
                        or ord(c) < 32
                        or ord(c) == 127
                        for c in location
                    )
                ):
                    raise DownloadTransportError(
                        "Invalid redirect location."
                    )

                next_url = urljoin(
                    current_url, location
                )

                if (
                    urlsplit(current_url).scheme.lower() == "https"
                    and urlsplit(next_url).scheme.lower() != "https"
                ):
                    raise DownloadSecurityError(
                        "HTTPS downgrade rejected."
                    )

                current_url = next_url
                redirects += 1
                continue

            if response.status != 200:
                raise DownloadTransportError(
                    f"Unexpected HTTP status: "
                    f"{response.status}"
                )

            encoding = headers.get(
                "content-encoding", "identity"
            ).strip().lower()

            if encoding != "identity":
                raise DownloadTransportError(
                    "Unsupported content encoding."
                )

            yield ResolvedResponse(
                original_url=url,
                final_url=current_url,
                redirect_count=redirects,
                response=DownloadResponse(
                    status=response.status,
                    headers=headers,
                    chunks=response.chunks,
                ),
            )

            return

        finally:
            if response.close is not None:
                response.close()
