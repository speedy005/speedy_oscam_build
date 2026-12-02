"""Persistent, read-only Nitro URL prechecks.

The caller must own the runtime instance lock and supply
the shared reentrant process admission lock.

No download, installation or recovery authority is granted.
"""

import json
from pathlib import Path

from app.core.nitro_url_descriptor import (
    NitroURLDescriptorError,
    sealed_url_descriptor,
)

from app.core.nitro_url_fd_policy import (
    MAX_TIMEOUT_SECONDS,
    build_url_fd_command,
)

from app.core.process_release import (
    release_completed_process,
)

from app.core.runtime_recovery import (
    require_process_evidence_clear,
)

from app.services.nitro_check_policy import (
    NitroCheckPolicy,
)

from app.services.nitro_url_check import (
    NitroURLCheckResult,
)

from app.services.speedy_update_supervision import (
    UpdateCleanupUnresolved,
    run_supervised_update,
)


_RESULT_FIELDS = frozenset({
    "service",
    "status",
    "http_status",
    "attempted",
    "read_only",
    "download_authorized",
})


def validate_url_worker_result(payload, policy):
    """Validate the complete worker response and its semantics."""

    if type(policy) is not NitroCheckPolicy:
        return False

    if type(payload) is not dict:
        return False

    if set(payload) != _RESULT_FIELDS:
        return False

    if payload["service"] != "Speedy Nitro URL Check":
        return False

    if payload["read_only"] is not True:
        return False

    if payload["download_authorized"] is not False:
        return False

    if type(payload["attempted"]) is not bool:
        return False

    status = payload["status"]
    code = payload["http_status"]

    if type(status) is not str:
        return False

    if status == "target-rejected":
        return (
            payload["attempted"] is False
            and code is None
        )

    if status in ("timed-out", "check-failed"):
        return (
            payload["attempted"] is True
            and code is None
        )

    if status not in (
        "reachable",
        "redirect-unverified",
        "authentication-required",
        "unreachable",
    ):
        return False

    if (
        type(code) is not int
        or not 100 <= code <= 599
        or payload["attempted"] is not True
    ):
        return False

    try:
        return (
            policy.classify_http_status(code)
            == status
        )

    except (TypeError, ValueError):
        return False


def _unique_json_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate worker result field")

        result[key] = value

    return result


def _reject_json_constant(value):
    raise ValueError("Invalid worker JSON constant")


def run_persistent_url_check(
    url,
    *,
    policy,
    process_root,
    workdir,
    admission_lock,
    abort_requested=None,
):
    """Perform one bounded precheck using a protected URL worker."""

    if type(policy) is not NitroCheckPolicy:
        raise ValueError("Invalid Nitro URL policy")

    if (
        abort_requested is not None
        and not callable(abort_requested)
    ):
        raise ValueError("Invalid URL cancellation callback")

    def cancelled():
        return (
            abort_requested is not None
            and bool(abort_requested())
        )

    if cancelled():
        return NitroURLCheckResult(
            status="cancelled",
            attempted=False,
        )

    decision = policy.url_check_decision(url)

    if decision != "eligible":
        return NitroURLCheckResult(
            status=decision,
            attempted=False,
        )

    timeout = policy.url_check_timeout

    # Reject unsupported budgets rather than silently
    # changing the user's configured timeout.
    if not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        return NitroURLCheckResult(
            status="unsupported-timeout",
            attempted=False,
        )

    with admission_lock:
        require_process_evidence_clear(process_root)

        if cancelled():
            return NitroURLCheckResult(
                status="cancelled",
                attempted=False,
            )

        try:
            with sealed_url_descriptor(url) as fd:
                command = build_url_fd_command(
                    fd,
                    timeout,
                )

                try:
                    result = run_supervised_update(
                        command,
                        process_root=process_root,
                        workdir=Path(workdir),
                        admission_lock=admission_lock,
                        timeout_seconds=timeout,
                        abort_requested=cancelled,
                        child_fds=(fd,),
                    )

                except ValueError:
                    # Cancellation may arrive before the
                    # supervisor creates its reservation.
                    require_process_evidence_clear(
                        process_root
                    )

                    if cancelled():
                        return NitroURLCheckResult(
                            status="cancelled",
                            attempted=False,
                        )

                    raise

        except NitroURLDescriptorError:
            return NitroURLCheckResult(
                status="target-rejected",
                attempted=False,
            )

        try:
            release_completed_process(
                process_root,
                result.phase_id,
            )

            require_process_evidence_clear(
                process_root
            )

        except Exception as exc:
            raise UpdateCleanupUnresolved(
                "URL check journal release unresolved: "
                + result.phase_id
            ) from exc

    if result.cancelled or cancelled():
        return NitroURLCheckResult(
            status="cancelled",
            attempted=True,
        )

    if (
        not result.successful
        or result.output_exceeded
    ):
        # The current supervisor result does not expose
        # a distinct termination reason. Do not invent one.
        return NitroURLCheckResult(
            status="check-failed",
            attempted=True,
        )

    try:
        payload = json.loads(
            result.output,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )

    except (TypeError, ValueError, RecursionError):
        return NitroURLCheckResult(
            status="check-failed",
            attempted=True,
        )

    if not validate_url_worker_result(
        payload, policy
    ):
        return NitroURLCheckResult(
            status="check-failed",
            attempted=True,
        )

    return NitroURLCheckResult(
        status=payload["status"],
        attempted=payload["attempted"],
        http_status=payload["http_status"],
    )
