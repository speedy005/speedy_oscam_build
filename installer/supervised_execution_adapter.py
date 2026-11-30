"""Transaction-bound adapter for supervised installer phases.

This module does not grant execution authorization.
No direct process execution fallback is supported.
"""

from installer.process_execution import ProcessExecutionResult

from installer.process_supervisor_execution import (
    run_supervised_installer_process,
)

from installer.transaction_integration import (
    VerifiedPreparation,
    verify_live_preparation,
)


INSTALLER_PHASES = (
    "offline_bootstrap",
    "offline_dependencies",
    "dependency_check",
)


class SupervisedExecutionAdapterError(RuntimeError):
    """Invalid supervised installer phase or result."""


def execute_supervised_phase(
    preparation,
    *,
    phase,
    expected_backend_sha256,
    timeout=300,
    release_phase_token=None,
    local_confirmed=False,
    local_runtime_result=None,
):
    """Forward one verified phase to the protected supervisor."""

    if type(preparation) is not VerifiedPreparation:
        raise SupervisedExecutionAdapterError(
            "Original verified preparation required."
        )

    if type(phase) is not str or phase not in INSTALLER_PHASES:
        raise SupervisedExecutionAdapterError(
            "Invalid supervised installation phase."
        )

    if (
        type(expected_backend_sha256) is not str
        or len(expected_backend_sha256) != 64
        or expected_backend_sha256 == "0" * 64
        or any(
            char not in "0123456789abcdef"
            for char in expected_backend_sha256
        )
    ):
        raise SupervisedExecutionAdapterError(
            "Invalid isolation backend digest."
        )

    if type(timeout) is not int or not 1 <= timeout <= 1800:
        raise SupervisedExecutionAdapterError(
            "Invalid supervised installation timeout."
        )

    if verify_live_preparation(preparation) is not preparation:
        raise SupervisedExecutionAdapterError(
            "Original live preparation required."
        )

    if (
        release_phase_token is not None
        and local_runtime_result is not None
    ):
        raise SupervisedExecutionAdapterError(
            "Local evidence not allowed for release execution."
        )

    if release_phase_token is None:
        result = run_supervised_installer_process(
            preparation,
            phase=phase,
            expected_backend_sha256=expected_backend_sha256,
            timeout=timeout,
            local_confirmed=local_confirmed,
            **(
                {"local_runtime_result": local_runtime_result}
                if local_runtime_result is not None
                else {}
            ),
        )
    else:
        from installer.release_phase_binding import (
            verify_release_phase_binding,
        )

        verify_release_phase_binding(
            preparation,
            release_phase_token,
            phase=phase,
            expected_backend_sha256=expected_backend_sha256,
            timeout=timeout,
        )

        result = run_supervised_installer_process(
            preparation,
            phase=phase,
            expected_backend_sha256=expected_backend_sha256,
            timeout=timeout,
            release_phase_token=release_phase_token,
        )

        verify_release_phase_binding(
            preparation,
            release_phase_token,
            phase=phase,
            expected_backend_sha256=expected_backend_sha256,
            timeout=timeout,
        )

    if (
        type(result) is not ProcessExecutionResult
        or type(result.returncode) is not int
        or result.returncode != 0
    ):
        raise SupervisedExecutionAdapterError(
            "Successful supervised process result required."
        )

    if verify_live_preparation(preparation) is not preparation:
        raise SupervisedExecutionAdapterError(
            "Live preparation changed after execution."
        )

    return result
