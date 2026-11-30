"""Independent verified download orchestration."""

from dataclasses import dataclass

from .control import DownloadControl
from .progress import DownloadProgress
from .redirects import open_verified_response
from .response import DownloadTransportError
from .storage import (
    StoredDownload,
    store_verified_stream,
)
from .streaming import (
    MAX_STREAM_BYTES,
    SHA256_PATTERN,
    StreamIntegrityError,
    validate_expected_checksums,
)


@dataclass(frozen=True)
class VerifiedDownload:
    archive: StoredDownload
    original_url: str
    final_url: str
    redirect_count: int


def validate_content_length(headers, expected_size):
    length = headers.get("content-length")

    if length is None:
        return

    if (
        not isinstance(length, str)
        or not length.isascii()
        or not length.isdecimal()
        or len(length) > 10
    ):
        raise DownloadTransportError(
            "Invalid content length."
        )

    if int(length) != expected_size:
        raise DownloadTransportError(
            "Content length mismatch."
        )


def download_verified_archive(
    url,
    directory,
    filename,
    *,
    expected_size,
    expected_sha256,
    expected_md5=None,
    resolver,
    transport,
    provider_policy=None,
    control=None,
    on_progress=None,
):
    """Download and publish an independently verified archive."""

    if (
        type(expected_size) is not int
        or not 0 < expected_size <= MAX_STREAM_BYTES
    ):
        raise DownloadTransportError(
            "Invalid expected size."
        )

    try:
        validate_expected_checksums(
            expected_sha256,
            expected_md5,
        )
    except StreamIntegrityError as exc:
        raise DownloadTransportError(str(exc)) from exc

    if on_progress is not None and not callable(on_progress):
        raise DownloadTransportError(
            "Invalid progress callback."
        )

    if control is None:
        control = DownloadControl()

    progress = DownloadProgress(expected_size)

    def checked_resolver(host, port):
        control.check()
        addresses = []

        for address in resolver(host, port):
            control.check()

            if len(addresses) >= 64:
                raise DownloadTransportError(
                    "Too many resolved addresses."
                )

            addresses.append(address)

        control.check()
        return addresses

    def checked_transport(target):
        control.check()

        response = transport(target)

        try:
            control.check()
        except BaseException:
            if response.close is not None:
                response.close()
            raise

        return response

    control.check()

    with open_verified_response(
        url,
        resolver=checked_resolver,
        transport=checked_transport,
        provider_policy=provider_policy,
    ) as resolved:

        response = resolved.response

        validate_content_length(
            response.headers,
            expected_size,
        )

        def tracked_chunks():
            downloaded = 0

            for chunk in control.guard_chunks(
                response.chunks
            ):
                if not isinstance(chunk, bytes):
                    raise DownloadTransportError(
                        "Invalid download chunk."
                    )

                if downloaded + len(chunk) > expected_size:
                    raise DownloadTransportError(
                        "Download exceeds expected size."
                    )

                yield chunk

                downloaded += len(chunk)

                if chunk:
                    snapshot = progress.update(downloaded)

                    if on_progress is not None:
                        on_progress(snapshot)

                control.check()

            control.check()

        archive = store_verified_stream(
            directory,
            filename,
            tracked_chunks(),
            expected_size=expected_size,
            expected_sha256=expected_sha256,
            **(
                {"expected_md5": expected_md5}
                if expected_md5 is not None
                else {}
            ),
        )

        return VerifiedDownload(
            archive=archive,
            original_url=resolved.original_url,
            final_url=resolved.final_url,
            redirect_count=resolved.redirect_count,
        )
