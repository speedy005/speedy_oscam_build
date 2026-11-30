"""Controlled waiting for an exclusively owned installer child.

This component does not create processes, establish exclusive
wait ownership, prove descendant termination or authorize
production execution.
"""

import time

from dataclasses import dataclass

from installer.owned_process_reference import (
    open_owned_process_reference,
)


class OwnedProcessSupervisionError(RuntimeError):
    """Child completion could not be safely established."""


@dataclass(frozen=True)
class OwnedProcessCompletion:
    pid: int
    returncode: int
    timed_out: bool


def _validate_timeout(value):
    if type(value) is not int or not 1 <= value <= 1800:
        raise OwnedProcessSupervisionError(
            "Invalid supervision timeout."
        )


def _observe_until(reference, timeout):
    deadline = time.monotonic() + timeout

    while True:
        observation = reference.observe_exit()

        if observation is not None:
            return observation

        remaining = deadline - time.monotonic()

        if remaining <= 0:
            return None

        time.sleep(min(0.05, remaining))


def _collect_completion(
    process,
    observation,
    *,
    timed_out,
):
    if (
        type(observation.pid) is not int
        or observation.pid != process.pid
        or type(observation.returncode) is not int
    ):
        raise OwnedProcessSupervisionError(
            "Invalid child exit evidence."
        )

    try:
        actual = process.wait(timeout=1)
    except Exception as exc:
        raise OwnedProcessSupervisionError(
            "Child reaping unconfirmed."
        ) from exc

    if (
        type(actual) is not int
        or actual != observation.returncode
    ):
        raise OwnedProcessSupervisionError(
            "Child exit evidence mismatch."
        )

    return OwnedProcessCompletion(
        pid=observation.pid,
        returncode=actual,
        timed_out=timed_out,
    )


def _terminate_and_collect(
    process,
    reference,
    *,
    cleanup_timeout,
    timed_out,
):
    reference.terminate()

    observation = _observe_until(
        reference,
        cleanup_timeout,
    )

    if observation is None:
        raise OwnedProcessSupervisionError(
            "Child termination unconfirmed; recovery required."
        )

    return _collect_completion(
        process,
        observation,
        timed_out=timed_out,
    )


def supervise_owned_process(
    process,
    *,
    timeout=300,
    cleanup_timeout=10,
):
    """Observe and reap a child under exclusive wait ownership.

    The caller must establish exclusive child ownership before
    launching the process and retain it until completion.
    """

    _validate_timeout(timeout)
    _validate_timeout(cleanup_timeout)

    with open_owned_process_reference(
        process.pid
    ) as reference:

        try:
            observation = _observe_until(
                reference,
                timeout,
            )

        except BaseException:
            try:
                _terminate_and_collect(
                    process,
                    reference,
                    cleanup_timeout=cleanup_timeout,
                    timed_out=False,
                )
            except BaseException as cleanup_error:
                raise OwnedProcessSupervisionError(
                    "Child cleanup failed; recovery required."
                ) from cleanup_error

            raise

        if observation is not None:
            return _collect_completion(
                process,
                observation,
                timed_out=False,
            )

        try:
            return _terminate_and_collect(
                process,
                reference,
                cleanup_timeout=cleanup_timeout,
                timed_out=True,
            )
        except Exception as exc:
            raise OwnedProcessSupervisionError(
                "Child cleanup failed; recovery required."
            ) from exc
