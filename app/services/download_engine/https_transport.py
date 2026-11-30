"""IP-pinned HTTP and HTTPS transport."""

import http.client
import socket
import ssl

from urllib.parse import urlsplit

from .network import (
    DownloadTarget,
    validate_public_address,
)

from .response import (
    DownloadResponse,
    PatchDownloadError,
)


DEFAULT_TIMEOUT = 15.0
CHUNK_SIZE = 64 * 1024


def _connect_address(
    address: str,
    port: int,
    timeout: float,
):
    """Connect directly to a validated numeric IP."""

    address = validate_public_address(address)

    family = (
        socket.AF_INET6
        if ":" in address
        else socket.AF_INET
    )

    sock = socket.socket(
        family, socket.SOCK_STREAM
    )

    try:
        sock.settimeout(timeout)
        sock.connect((address, port))
        return sock

    except BaseException:
        sock.close()
        raise


class PinnedHTTPSConnection(
    http.client.HTTPSConnection
):
    """HTTPS connection without repeated DNS lookup."""

    def __init__(
        self,
        hostname,
        address,
        port=443,
        timeout=DEFAULT_TIMEOUT,
    ):
        self.address = validate_public_address(
            address
        )

        context = ssl.create_default_context()

        context.minimum_version = (
            ssl.TLSVersion.TLSv1_2
        )

        super().__init__(
            hostname,
            port=port,
            timeout=timeout,
            context=context,
        )

    def connect(self):
        raw = _connect_address(
            self.address,
            self.port,
            self.timeout,
        )

        try:
            self.sock = self._context.wrap_socket(
                raw,
                server_hostname=self.host,
            )

        except BaseException:
            raw.close()
            raise


class PinnedHTTPConnection(
    http.client.HTTPConnection
):
    """Explicit HTTP compatibility without DNS lookup."""

    def __init__(
        self,
        hostname,
        address,
        port=80,
        timeout=DEFAULT_TIMEOUT,
    ):
        self.address = validate_public_address(
            address
        )

        super().__init__(
            hostname,
            port=port,
            timeout=timeout,
        )

    def connect(self):
        self.sock = _connect_address(
            self.address,
            self.port,
            self.timeout,
        )


def open_download_response(
    target: DownloadTarget,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    allow_http: bool = False,
) -> DownloadResponse:
    """Open a response using only validated addresses."""

    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 0 < timeout <= 120
    ):
        raise PatchDownloadError(
            "Invalid connection timeout."
        )

    parts = urlsplit(target.url)

    if (
        not parts.hostname
        or parts.hostname.rstrip(".").lower()
        != target.hostname
        or parts.username is not None
        or parts.password is not None
        or "#" in target.url
    ):
        raise PatchDownloadError(
            "Invalid download target."
        )

    if parts.scheme == "https":
        connection_class = PinnedHTTPSConnection
        expected_port = 443

    elif parts.scheme == "http" and allow_http:
        connection_class = PinnedHTTPConnection
        expected_port = 80

    else:
        raise PatchDownloadError(
            "Unsupported transport protocol."
        )

    if (
        target.port != expected_port
        or parts.port not in (None, expected_port)
    ):
        raise PatchDownloadError(
            "Invalid transport port."
        )

    if not target.addresses:
        raise PatchDownloadError(
            "No validated download addresses."
        )

    addresses = tuple(
        validate_public_address(address)
        for address in target.addresses
    )

    request_path = parts.path or "/"

    if parts.query:
        request_path += "?" + parts.query

    last_error = None

    for address in addresses:
        connection = connection_class(
            target.hostname,
            address,
            port=target.port,
            timeout=timeout,
        )

        response = None

        try:
            connection.request(
                "GET",
                request_path,
                headers={
                    "Accept-Encoding": "identity",
                    "User-Agent":
                        "Speedy-OSCam-Build-Station",
                    "Connection": "close",
                },
            )

            response = connection.getresponse()

            headers = {}

            for key, value in response.getheaders():
                key = key.lower()

                if key in headers:
                    raise PatchDownloadError(
                        "Duplicate response header."
                    )

                headers[key] = value

            if "transfer-encoding" in headers:
                if (
                    headers["transfer-encoding"]
                    .strip().lower() != "chunked"
                    or "content-length" in headers
                ):
                    raise PatchDownloadError(
                        "Invalid response framing."
                    )

            def chunks():
                try:
                    while True:
                        chunk = response.read(
                            CHUNK_SIZE
                        )

                        if not chunk:
                            break

                        yield chunk

                except http.client.HTTPException as exc:
                    raise PatchDownloadError(
                        "Invalid HTTP response stream."
                    ) from exc

            def close():
                try:
                    response.close()
                finally:
                    connection.close()

            return DownloadResponse(
                status=response.status,
                headers=headers,
                chunks=chunks(),
                close=close,
            )

        except BaseException as exc:
            try:
                if response is not None:
                    response.close()
            finally:
                connection.close()

            if isinstance(
                exc, ssl.SSLCertVerificationError
            ):
                raise PatchDownloadError(
                    "TLS certificate verification failed."
                ) from exc

            if isinstance(
                exc, (OSError, http.client.HTTPException)
            ):
                last_error = exc
                continue

            raise

    raise PatchDownloadError(
        "All validated download addresses failed."
    ) from last_error
