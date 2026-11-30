"""Transport-independent patch download orchestration."""

from dataclasses import dataclass
import hashlib
from typing import Callable, Iterable, Mapping
from urllib.parse import urljoin, urlsplit

from .download_security import (
    DownloadTarget,
    prepare_download_target,
)


MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
MAX_REDIRECTS = 5

REDIRECT_CODES = frozenset({
    301, 302, 303, 307, 308,
})


from app.services.download_engine.response import (
    DownloadTransportError as PatchDownloadError,
)


from app.services.download_engine.response import (
    DownloadResponse,
)


@dataclass(frozen=True)
class DownloadResult:
    original_url: str
    final_url: str
    data: bytes
    sha256: str
    redirect_count: int

    @property
    def size_bytes(self) -> int:
        return len(self.data)


def download_patch(
    url: str,
    *,
    resolver: Callable[
        [str, int], Iterable[str]
    ],
    transport: Callable[
        [DownloadTarget], DownloadResponse
    ],
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    allow_http: bool = False,
) -> DownloadResult:
    """Download a patch using the shared redirect engine."""

    from app.services.download_engine.redirects import (
        open_verified_response,
    )
    from app.services.download_engine.response import (
        DownloadTransportError,
    )
    from app.services.download_engine.network import (
        DownloadSecurityError,
    )

    if (
        type(max_bytes) is not int
        or not 0 < max_bytes <= MAX_DOWNLOAD_BYTES
    ):
        raise PatchDownloadError("Invalid download size limit.")

    try:
        with open_verified_response(
            url,
            resolver=resolver,
            transport=transport,
            max_redirects=max_redirects,
            allow_http=allow_http,
        ) as resolved:

            response = resolved.response
            declared_size = None
            length = response.headers.get("content-length")

            if length is not None:
                if (
                    not length.isascii()
                    or not length.isdecimal()
                    or len(length) > 10
                ):
                    raise PatchDownloadError(
                        "Invalid content length."
                    )

                declared_size = int(length)

                if declared_size > max_bytes:
                    raise PatchDownloadError(
                        "Download exceeds size limit."
                    )

            output = bytearray()
            digest = hashlib.sha256()

            for chunk in response.chunks:
                if not isinstance(chunk, bytes):
                    raise PatchDownloadError(
                        "Invalid download chunk."
                    )

                if not chunk:
                    continue

                if len(output) + len(chunk) > max_bytes:
                    raise PatchDownloadError(
                        "Download exceeds size limit."
                    )

                if (
                    declared_size is not None
                    and len(output) + len(chunk) > declared_size
                ):
                    raise PatchDownloadError(
                        "Content length mismatch."
                    )

                output.extend(chunk)
                digest.update(chunk)

            if (
                declared_size is not None
                and len(output) != declared_size
            ):
                raise PatchDownloadError(
                    "Content length mismatch."
                )

            return DownloadResult(
                original_url=url,
                final_url=resolved.final_url,
                data=bytes(output),
                sha256=digest.hexdigest(),
                redirect_count=resolved.redirect_count,
            )

    except DownloadSecurityError as exc:
        if str(exc) == "HTTPS downgrade rejected.":
            raise PatchDownloadError(str(exc)) from exc
        raise

    except DownloadTransportError as exc:
        raise PatchDownloadError(str(exc)) from exc

    except OSError as exc:
        raise PatchDownloadError(
            "Download transport failed."
        ) from exc
