"""Bounded observation of protected child termination."""

import math
import time


class ProcessCompletionError(RuntimeError):
    """Child termination could not be confirmed."""


def await_child_exit(
    leader_exited,
    *,
    timeout_seconds=2.0,
    poll_seconds=0.05,
    clock=time.monotonic,
    sleep=time.sleep,
):
    """Observe termination without reaping or signalling."""

    for value in (timeout_seconds, poll_seconds):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ValueError("Invalid completion interval.")

    deadline = clock() + timeout_seconds

    while True:
        try:
            exited = leader_exited()
        except Exception as exc:
            raise ProcessCompletionError(
                "Unable to observe child termination."
            ) from exc

        if exited is True:
            return

        if exited is not False:
            raise ProcessCompletionError(
                "Invalid child termination observation."
            )

        remaining = deadline - clock()

        if remaining <= 0:
            raise ProcessCompletionError(
                "Child termination deadline exceeded."
            )

        sleep(min(poll_seconds, remaining))



def finish_owned_child(
    process,
    leader_exited,
    *,
    timeout_seconds=2.0,
):
    """Close output and reap only a confirmed exited child.

    The caller must retain ownership on failure.
    This function never sends a signal.
    """
    try:
        if process.stdout is not None:
            process.stdout.close()
    finally:
        if process.returncode is None:
            await_child_exit(
                leader_exited,
                timeout_seconds=timeout_seconds,
            )

            process.wait(timeout=timeout_seconds)
