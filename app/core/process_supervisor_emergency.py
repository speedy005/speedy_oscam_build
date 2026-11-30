"""Bounded emergency collection of an owned supervisor."""

import math
import os
import time

from app.core.process_exit_evidence import (
    observe_child_exit,
    reap_observed_child,
    confirm_reaped_child,
)


class SupervisorEmergencyError(RuntimeError):
    """Emergency supervisor collection remains unresolved."""


def collect_emergency_supervisor(
    owner,
    *,
    timeout_seconds=12.0,
    poll_seconds=0.05,
    clock=time.monotonic,
    sleep=time.sleep,
):
    """Collect only the directly owned supervisor.

    This function never authorizes publication, journal release
    or successful descendant verification.

    The caller must own exclusive supervisor wait access.
    """

    for value in (timeout_seconds, poll_seconds):
        if (
            type(value) not in (int, float)
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ValueError(
                "Positive finite interval required."
            )

    with owner._lock:
        process = owner.process

        if process is None:
            return None

        if (
            type(process.pid) is not int
            or process.pid <= 0
            or process.pid == os.getpid()
        ):
            raise SupervisorEmergencyError(
                "Invalid supervisor identity."
            )

        if process.returncode is not None:
            raise SupervisorEmergencyError(
                "Supervisor already collected."
            )

        deadline = clock() + timeout_seconds

        # Closing the gate prevents an unreleased command
        # from starting. Closing the control channel requests
        # parent-loss cleanup for a released supervisor.
        owner.close()

        if process.stdout is not None:
            process.stdout.close()

        while True:
            remaining = deadline - clock()

            if remaining <= 0:
                raise SupervisorEmergencyError(
                    "Emergency supervisor deadline exceeded."
                )

            observed = os.waitid(
                os.P_PID,
                process.pid,
                os.WEXITED | os.WNOHANG | os.WNOWAIT,
            )

            if observed is not None:
                if observed.si_pid != process.pid:
                    raise SupervisorEmergencyError(
                        "Supervisor exit identity mismatch."
                    )

                evidence = observe_child_exit(
                    process.pid
                )

                if evidence.pid != process.pid:
                    raise SupervisorEmergencyError(
                        "Supervisor evidence mismatch."
                    )

                reaped = reap_observed_child(evidence)

                process.returncode = reaped.returncode

                return confirm_reaped_child(
                    evidence,
                    pid=process.pid,
                    wait_returncode=reaped.returncode,
                    process_returncode=process.returncode,
                )

            sleep(min(poll_seconds, remaining))
