"""Bounded, sealed Linux memory descriptors for Nitro URL checks."""

import fcntl
import os
import stat

from contextlib import contextmanager


MAX_URL_BYTES = 8192

MEMFD_NAME = "speedy-nitro-url-v1"

REQUIRED_SEALS = (
    fcntl.F_SEAL_WRITE
    | fcntl.F_SEAL_GROW
    | fcntl.F_SEAL_SHRINK
    | fcntl.F_SEAL_SEAL
)


class NitroURLDescriptorError(ValueError):
    """Invalid or unavailable protected URL descriptor."""


def _encode_url(url):
    """Validate transport representation, not network authority."""

    if type(url) is not str:
        raise NitroURLDescriptorError(
            "Invalid URL payload type."
        )

    if not url or len(url) > MAX_URL_BYTES:
        raise NitroURLDescriptorError(
            "Invalid URL payload length."
        )

    if any(
        ord(character) <= 32
        or ord(character) == 127
        for character in url
    ):
        raise NitroURLDescriptorError(
            "Invalid URL payload characters."
        )

    try:
        payload = url.encode("utf-8", errors="strict")

    except UnicodeError:
        raise NitroURLDescriptorError(
            "Invalid URL payload encoding."
        ) from None

    if not 1 <= len(payload) <= MAX_URL_BYTES:
        raise NitroURLDescriptorError(
            "Invalid URL payload size."
        )

    return payload


def validate_url_descriptor(fd):
    """Validate a sealed, bounded, anonymous URL descriptor."""

    if type(fd) is not int or fd < 3:
        raise NitroURLDescriptorError(
            "Invalid URL descriptor number."
        )

    try:
        info = os.fstat(fd)

        if not stat.S_ISREG(info.st_mode):
            raise NitroURLDescriptorError(
                "Invalid URL descriptor type."
            )

        if info.st_uid != os.geteuid():
            raise NitroURLDescriptorError(
                "Invalid URL descriptor owner."
            )

        if info.st_nlink != 0:
            raise NitroURLDescriptorError(
                "URL descriptor must be anonymous."
            )

        if not 1 <= info.st_size <= MAX_URL_BYTES:
            raise NitroURLDescriptorError(
                "Invalid URL descriptor size."
            )

        if stat.S_IMODE(info.st_mode) != 0o600:
            raise NitroURLDescriptorError(
                "Invalid URL descriptor permissions."
            )

        if os.get_inheritable(fd):
            raise NitroURLDescriptorError(
                "Unexpected inheritable URL descriptor."
            )

        target = os.readlink(
            f"/proc/self/fd/{fd}"
        )

        expected = (
            f"/memfd:{MEMFD_NAME} (deleted)"
        )

        if target != expected:
            raise NitroURLDescriptorError(
                "Invalid anonymous URL descriptor identity."
            )

        seals = fcntl.fcntl(
            fd, fcntl.F_GET_SEALS
        )

        if seals & REQUIRED_SEALS != REQUIRED_SEALS:
            raise NitroURLDescriptorError(
                "URL descriptor is not fully sealed."
            )

        flags = fcntl.fcntl(
            fd, fcntl.F_GETFL
        )

        if flags & os.O_ACCMODE == os.O_WRONLY:
            raise NitroURLDescriptorError(
                "URL descriptor is not readable."
            )

        return info

    except OSError:
        raise NitroURLDescriptorError(
            "URL descriptor unavailable."
        ) from None


def read_url_descriptor(fd):
    """Read exactly one immutable URL without changing its offset."""

    before = validate_url_descriptor(fd)

    try:
        payload = os.pread(
            fd, MAX_URL_BYTES + 1, 0
        )

        after = validate_url_descriptor(fd)

    except OSError:
        raise NitroURLDescriptorError(
            "URL descriptor read failed."
        ) from None

    if (
        len(payload) != before.st_size
        or before.st_size != after.st_size
        or before.st_dev != after.st_dev
        or before.st_ino != after.st_ino
        or before.st_ctime_ns != after.st_ctime_ns
    ):
        raise NitroURLDescriptorError(
            "URL descriptor identity changed."
        )

    try:
        url = payload.decode(
            "utf-8", errors="strict"
        )

    except UnicodeError:
        raise NitroURLDescriptorError(
            "Invalid URL descriptor encoding."
        ) from None

    if _encode_url(url) != payload:
        raise NitroURLDescriptorError(
            "Invalid URL descriptor payload."
        )

    return url


@contextmanager
def sealed_url_descriptor(url):
    """Own and close a sealed anonymous URL descriptor."""

    payload = _encode_url(url)

    fd = None

    try:
        try:
            fd = os.memfd_create(
                MEMFD_NAME,
                os.MFD_CLOEXEC
                | os.MFD_ALLOW_SEALING,
            )

            if fd < 3:
                replacement = fcntl.fcntl(
                    fd,
                    fcntl.F_DUPFD_CLOEXEC,
                    3,
                )
                os.close(fd)
                fd = replacement

            os.fchmod(fd, 0o600)

            offset = 0

            while offset < len(payload):
                written = os.write(
                    fd, payload[offset:]
                )

                if written <= 0:
                    raise NitroURLDescriptorError(
                        "Incomplete URL descriptor write."
                    )

                offset += written

            fcntl.fcntl(
                fd,
                fcntl.F_ADD_SEALS,
                REQUIRED_SEALS,
            )

        except OSError:
            raise NitroURLDescriptorError(
                "Protected URL memory unavailable."
            ) from None

        if read_url_descriptor(fd) != url:
            raise NitroURLDescriptorError(
                "Protected URL verification failed."
            )

        yield fd

    finally:
        if fd is not None:
            os.close(fd)
