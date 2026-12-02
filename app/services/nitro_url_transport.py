"""Read-only, IP-pinned HTTPS HEAD transport for Nitro.

Socket timeouts and a shared monotonic deadline are used.
A supervising process is required for a strict wall-clock
deadline covering DNS, TLS and response parsing.
"""

import http.client
import math
import socket
import ssl
import time

from urllib.parse import urlsplit

from app.services.download_engine.network import (
    DownloadTarget,
    prepare_download_target,
)

from app.services.download_engine.https_transport import (
    PinnedHTTPSConnection,
)


MAX_PROBE_TIMEOUT = 120


def resolve_public_host(hostname, port):
    """Resolve a host once; address validation is separate."""

    return [
        item[4][0]
        for item in socket.getaddrinfo(
            hostname,
            port,
            type=socket.SOCK_STREAM,
            proto=socket.IPPROTO_TCP,
        )
    ]


def probe_https_head(target, *, timeout):
    """Return one HTTP status without following redirects."""

    if type(target) is not DownloadTarget:
        raise ValueError("Invalid HTTPS target")

    if (
        type(timeout) not in (int, float)
        or not math.isfinite(timeout)
        or not 0 < timeout <= MAX_PROBE_TIMEOUT
    ):
        raise ValueError("Invalid HTTPS probe timeout")

    if (
        not isinstance(target.url, str)
        or len(target.url) > 8192
        or "@" in target.url
    ):
        raise ValueError("Invalid HTTPS probe URL")

    # Revalidate the complete target without performing
    # another DNS lookup or accepting replacement IPs.
    validated = prepare_download_target(
        target.url,
        resolver=lambda host, port: target.addresses,
        allow_http=False,
    )

    if validated != target:
        raise ValueError("HTTPS target identity mismatch")

    parts = urlsplit(target.url)

    if parts.scheme != "https" or target.port != 443:
        raise ValueError("HTTPS required")

    request_path = parts.path or "/"

    if parts.query:
        request_path += "?" + parts.query

    if not request_path.startswith("/"):
        raise ValueError("Invalid HTTP request path")

    deadline = time.monotonic() + timeout

    last_error = None

    for address in target.addresses:
        remaining = deadline - time.monotonic()

        if remaining <= 0:
            raise TimeoutError("HTTPS probe deadline exceeded")

        connection = PinnedHTTPSConnection(
            target.hostname,
            address,
            port=443,
            timeout=remaining,
        )

        response = None

        try:
            connection.request(
                "HEAD",
                request_path,
                headers={
                    "Accept-Encoding": "identity",
                    "User-Agent": "Speedy-Nitro-URL-Check",
                    "Connection": "close",
                },
            )

            remaining = deadline - time.monotonic()

            if remaining <= 0:
                raise TimeoutError(
                    "HTTPS probe deadline exceeded"
                )

            if connection.sock is not None:
                connection.sock.settimeout(remaining)

            response = connection.getresponse()

            if time.monotonic() >= deadline:
                raise TimeoutError(
                    "HTTPS probe deadline exceeded"
                )

            status = response.status

            if (
                type(status) is not int
                or not 100 <= status <= 599
            ):
                raise ValueError("Invalid HTTP status")

            # Deliberately never call response.read().
            # A redirect is returned as an HTTP status.
            return status

        except ssl.SSLCertVerificationError:
            # Never retry with weakened certificate checks.
            raise

        except (OSError, http.client.HTTPException) as exc:
            last_error = exc

        finally:
            try:
                if response is not None:
                    response.close()
            finally:
                connection.close()

    if (
        isinstance(last_error, TimeoutError)
        or time.monotonic() >= deadline
    ):
        raise TimeoutError(
            "HTTPS probe timed out"
        ) from last_error

    raise OSError(
        "All validated HTTPS addresses failed"
    ) from last_error
