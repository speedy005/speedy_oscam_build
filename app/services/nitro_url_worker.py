"""Read-only Nitro URL probe subprocess.

The worker never downloads content, follows redirects,
installs software or authorizes subsequent operations.
"""

import json
import sys

from urllib.parse import urlsplit

from app.services.speedy_update_parent_guard import (
    arm_parent_guard,
)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]

    import os

    from app.core.nitro_url_descriptor import (
        NitroURLDescriptorError,
        read_url_descriptor,
    )

    from app.core.nitro_url_fd_policy import (
        FD_PROTOCOL,
        MAX_TIMEOUT_SECONDS,
    )

    if type(argv) not in (list, tuple):
        return 64

    if len(argv) != 4:
        return 64

    if any(type(item) is not str for item in argv):
        return 64

    parent_text, protocol, fd_text, timeout_text = argv

    if protocol != FD_PROTOCOL:
        return 64

    def decimal(value, minimum, maximum):
        if (
            not value
            or len(value) > 10
            or not value.isascii()
            or not value.isdecimal()
        ):
            raise ValueError("Invalid numeric argument.")

        number = int(value)

        if (
            str(number) != value
            or not minimum <= number <= maximum
        ):
            raise ValueError("Invalid numeric range.")

        return number

    try:
        parent = decimal(
            parent_text, 2, 2147483647
        )

        fd = decimal(
            fd_text, 3, 2147483647
        )

        timeout = decimal(
            timeout_text, 1, MAX_TIMEOUT_SECONDS
        )

    except ValueError:
        return 64

    # Arm kernel parent-death protection before
    # reading the protected payload or importing networking.
    try:
        arm_parent_guard(parent)

    except Exception:
        return 65

    # The descriptor was explicitly transferred across exec.
    # Restore close-on-exec and close the descriptor after reading.
    try:
        os.set_inheritable(fd, False)
        url = read_url_descriptor(fd)

    except (OSError, NitroURLDescriptorError):
        return 64

    finally:
        try:
            os.close(fd)
        except OSError:
            pass

    # Preserve the existing credential-free HTTPS policy.
    try:
        parts = urlsplit(url)

        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or "@" in url
            or "?" in url
            or "#" in url
            or chr(92) in url
            or parts.port not in (None, 443)
        ):
            return 64

    except ValueError:
        return 64

    # Import network modules only after arming
    # the kernel parent-death protection.
    from app.services.nitro_check_policy import (
        NitroCheckPolicy,
    )

    from app.services.nitro_url_check import (
        check_nitro_url,
    )

    from app.services.nitro_url_transport import (
        probe_https_head,
    )

    import socket

    def resolver(host, port):
        addresses = socket.getaddrinfo(
            host,
            port,
            type=socket.SOCK_STREAM,
        )

        return list(dict.fromkeys(
            entry[4][0]
            for entry in addresses
        ))

    result = check_nitro_url(
        url,
        policy=NitroCheckPolicy(
            False,
            timeout,
            True,
        ),
        resolver=resolver,
        probe=probe_https_head,
    )

    if (
        result.read_only is not True
        or result.download_authorized is not False
    ):
        return 66

    payload = {
        "service": "Speedy Nitro URL Check",
        "status": result.status,
        "http_status": result.http_status,
        "attempted": result.attempted,
        "read_only": True,
        "download_authorized": False,
    }

    encoded = json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        allow_nan=False,
    )

    if len(encoded.encode("utf-8")) > 4096:
        return 66

    print(encoded, flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
