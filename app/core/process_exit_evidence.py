"""Validate direct child exit observations.

This evidence describes only the direct child.
It does not establish descendant containment.
"""

import os
from dataclasses import dataclass


class ProcessExitEvidenceError(RuntimeError):
    """Missing or inconsistent child exit evidence."""


@dataclass(frozen=True)
class ProcessExitEvidence:
    pid: int
    returncode: int


def validate_pid(pid):
    if type(pid) is not int or not 1 <= pid <= 2147483647:
        raise ProcessExitEvidenceError(
            "Invalid child PID."
        )


def decode_exit_observation(pid, observation):
    """Decode an unreaped child's waitid observation."""

    validate_pid(pid)

    if observation is None:
        raise ProcessExitEvidenceError(
            "Child exit has not been observed."
        )

    observed_pid = getattr(observation, "si_pid", None)
    code = getattr(observation, "si_code", None)
    status = getattr(observation, "si_status", None)

    if (
        type(observed_pid) is not int
        or observed_pid != pid
    ):
        raise ProcessExitEvidenceError(
            "Child PID mismatch."
        )

    if type(code) is not int or type(status) is not int:
        raise ProcessExitEvidenceError(
            "Invalid child exit observation."
        )

    if code == os.CLD_EXITED:
        if not 0 <= status <= 255:
            raise ProcessExitEvidenceError(
                "Invalid child exit status."
            )

        returncode = status

    elif code in (os.CLD_KILLED, os.CLD_DUMPED):
        if not 1 <= status <= 64:
            raise ProcessExitEvidenceError(
                "Invalid child termination signal."
            )

        returncode = -status

    else:
        raise ProcessExitEvidenceError(
            "Observation is not a terminal child state."
        )

    return ProcessExitEvidence(
        pid=pid,
        returncode=returncode,
    )


def observe_child_exit(pid):
    """Observe a direct child without consuming its wait status."""

    validate_pid(pid)

    try:
        observation = os.waitid(
            os.P_PID,
            pid,
            os.WEXITED | os.WNOHANG | os.WNOWAIT,
        )
    except OSError as exc:
        raise ProcessExitEvidenceError(
            "Child exit observation unavailable."
        ) from exc

    return decode_exit_observation(pid, observation)


def confirm_reaped_child(
    evidence, *, pid, wait_returncode, process_returncode
):
    """Check agreement between observation and subsequent wait.

    The caller must own the child and serialize all wait operations.
    This function does not itself reap or signal a process.
    """

    validate_pid(pid)

    if type(evidence) is not ProcessExitEvidence:
        raise ProcessExitEvidenceError(
            "Invalid exit evidence."
        )

    if (
        type(evidence.pid) is not int
        or evidence.pid != pid
        or type(evidence.returncode) is not int
        or not -64 <= evidence.returncode <= 255
    ):
        raise ProcessExitEvidenceError(
            "Invalid exit evidence fields."
        )

    for value in (wait_returncode, process_returncode):
        if (
            type(value) is not int
            or value != evidence.returncode
        ):
            raise ProcessExitEvidenceError(
                "Child return code mismatch."
            )

    return evidence



def reap_observed_child(evidence):
    """Consume and validate the actual direct child wait status.

    The caller must own the child and serialize all wait operations.
    No signalling, blocking wait or synthetic exit status is allowed.
    """

    if type(evidence) is not ProcessExitEvidence:
        raise ProcessExitEvidenceError(
            "Invalid exit evidence."
        )

    pid = evidence.pid
    validate_pid(pid)

    confirm_reaped_child(
        evidence,
        pid=pid,
        wait_returncode=evidence.returncode,
        process_returncode=evidence.returncode,
    )

    try:
        waited_pid, status = os.waitpid(
            pid, os.WNOHANG
        )
    except OSError as exc:
        raise ProcessExitEvidenceError(
            "Actual child wait status unavailable."
        ) from exc

    if type(waited_pid) is not int or waited_pid != pid:
        raise ProcessExitEvidenceError(
            "Child was not reaped."
        )

    if type(status) is not int or not 0 <= status <= 65535:
        raise ProcessExitEvidenceError(
            "Invalid child wait status."
        )

    if not (
        os.WIFEXITED(status)
        or os.WIFSIGNALED(status)
    ):
        raise ProcessExitEvidenceError(
            "Child wait status is not terminal."
        )

    try:
        returncode = os.waitstatus_to_exitcode(status)
    except ValueError as exc:
        raise ProcessExitEvidenceError(
            "Invalid terminal wait status."
        ) from exc

    return confirm_reaped_child(
        evidence,
        pid=pid,
        wait_returncode=returncode,
        process_returncode=returncode,
    )
