"""Nonblocking output collection for protected builds."""

import codecs
import os
import selectors
import time


class ProcessOutputError(RuntimeError):
    """Protected output collection could not finish safely."""


def collect_process_output(
    process,
    append_output,
    leader_exited,
    on_leader_exit,
    *,
    abort_requested=None,
    drain_seconds=2.0,
    clock=time.monotonic,
    raw_output=False,
):
    """Drain output without waiting indefinitely for inherited pipes."""

    if type(raw_output) is not bool:
        raise ValueError("Invalid raw output mode.")

    if not 0 < drain_seconds < float("inf"):
        raise ValueError("Invalid output drain timeout.")

    if process.stdout is None:
        raise ProcessOutputError("Process output unavailable.")

    descriptor = process.stdout.fileno()
    previous_blocking = os.get_blocking(descriptor)

    decoder = None if raw_output else (
        codecs.getincrementaldecoder("utf-8")(
            errors="replace"
        )
    )

    pending = ""
    eof = False
    deadline = None

    def emit(text, final=False):
        nonlocal pending

        pending += text

        while "\n" in pending:
            line, pending = pending.split("\n", 1)
            append_output(line + "\n")

        # Bound memory use for output without newlines.
        while len(pending) >= 65536:
            append_output(pending[:65536])
            pending = pending[65536:]

        if final and pending:
            append_output(pending)
            pending = ""

    os.set_blocking(descriptor, False)

    try:
        with selectors.DefaultSelector() as selector:
            selector.register(
                descriptor, selectors.EVENT_READ
            )

            while True:
                if (
                    abort_requested is not None
                    and abort_requested()
                ):
                    raise ProcessOutputError(
                        "Process supervision failed; "
                        "recovery required."
                    )

                if deadline is None and leader_exited():
                    on_leader_exit()
                    deadline = clock() + drain_seconds

                if deadline is not None:
                    if eof:
                        return

                    if clock() >= deadline:
                        if not raw_output:
                            emit(decoder.decode(b"", final=True), True)

                        raise ProcessOutputError(
                            "Output pipe remained open after "
                            "process group termination."
                        )

                if eof:
                    time.sleep(0.05)
                    continue

                for key, mask in selector.select(0.05):
                    try:
                        chunk = os.read(
                            descriptor,
                            4096 if raw_output else 65536,
                        )
                    except BlockingIOError:
                        continue

                    if not chunk:
                        eof = True
                        selector.unregister(descriptor)
                        if not raw_output:
                            emit(decoder.decode(b"", final=True), True)
                        break

                    if raw_output:
                        append_output(chunk)
                    else:
                        emit(decoder.decode(chunk))

    finally:
        os.set_blocking(
            descriptor, previous_blocking
        )
