"""Bounded single-use diagnostic runtime report capture.

This buffer does not authenticate process ownership,
establish stream completeness or authorize execution.
"""

import hashlib

from installer.runtime_scheme_report import (
    MAX_REPORT_BYTES,
    decode_runtime_scheme_report,
)


class RuntimeSchemeCaptureError(RuntimeError):
    """Invalid runtime report capture."""


class RuntimeSchemeCapture:
    """Collect bounded raw bytes for one diagnostic report."""

    __slots__ = (
        "_buffer",
        "_state",
        "_extended",
    )

    def __init__(self, *, extended=False):
        if type(extended) is not bool:
            raise RuntimeSchemeCaptureError(
                "Invalid diagnostic capture selection."
            )

        self._extended = extended
        self._buffer = bytearray()
        self._state = "collecting"

    @property
    def state(self):
        return self._state

    @property
    def size(self):
        return len(self._buffer)

    def _require_collecting(self):
        if self._state != "collecting":
            raise RuntimeSchemeCaptureError(
                "Runtime capture is not active."
            )

    def _fail(self, message):
        self._buffer.clear()
        self._state = "failed"

        raise RuntimeSchemeCaptureError(message)

    def append(self, chunk):
        """Accept only bounded raw byte chunks."""

        self._require_collecting()

        if type(chunk) is not bytes or not chunk:
            self._fail(
                "Invalid runtime output chunk."
            )

        if len(chunk) > (
            (262144 if self._extended else MAX_REPORT_BYTES) - len(self._buffer)
        ):
            self._fail(
                "Runtime output limit exceeded."
            )

        if b"\x00" in chunk or b"\r" in chunk:
            self._fail(
                "Invalid runtime output bytes."
            )

        if self._buffer.endswith(b"\n"):
            self._fail(
                "Unexpected additional runtime output."
            )

        if (
            chunk.count(b"\n") > 1
            or (
                b"\n" in chunk
                and not chunk.endswith(b"\n")
            )
        ):
            self._fail(
                "Invalid runtime output framing."
            )

        self._buffer.extend(chunk)

    def finish(self, targets):
        """Consume the buffer exactly once.

        The caller must separately verify successful
        process completion and complete output drainage.
        """

        self._require_collecting()

        self._state = "failed"

        try:
            payload = bytes(self._buffer)

            if self._extended:
                from installer.runtime_scheme_report import (
                    decode_extended_runtime_scheme_report,
                )

                result = decode_extended_runtime_scheme_report(
                    payload,
                    targets,
                )

                self._state = "consumed"
                return result

            evidence = decode_runtime_scheme_report(
                payload,
                targets,
            )

            digest = hashlib.sha256(
                payload
            ).hexdigest()

        finally:
            self._buffer.clear()

        self._state = "consumed"

        return evidence, digest

    def abort(self):
        """Discard an unfinished diagnostic capture."""

        if self._state == "collecting":
            self._buffer.clear()
            self._state = "failed"
