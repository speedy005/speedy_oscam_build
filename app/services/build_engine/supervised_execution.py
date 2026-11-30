"""Protected build execution using the managed supervisor."""

from app.core.process_supervisor_start import (
    ProtectedSupervisorStart,
)
from app.core.process_supervisor_output import (
    collect_supervisor_output,
)
from app.core.process_supervisor_persistence import (
    finalize_and_persist_supervisor,
)
from app.core.process_handle import ProcessHandleError
from app.core.process_supervisor_emergency import (
    collect_emergency_supervisor,
)


def execute_supervised_build(
    runner,
    build_id,
    command,
    workdir,
    inherited_fds,
    timeout_seconds,
):
    """Execute one reserved build without legacy group signals."""

    owner = ProtectedSupervisorStart()

    try:
        runner.monitor.set_phase(build_id, "BUILD")

        with runner._lock:
            if (
                build_id in runner._cancelled
                or runner._shutting_down
            ):
                return runner.monitor.finish(
                    build_id,
                    success=False,
                    cancelled=True,
                    message="Build cancelled before startup.",
                )

            reservation = runner._reserve_session_process(
                build_id
            )

            owner.prepare(
                runner._process_root,
                reservation,
                command,
                workdir=workdir,
                inherited_fds=inherited_fds,
                timeout_seconds=timeout_seconds,
            )

            runner._register_supervisor_owner(
                build_id, owner
            )

            owner.release()

        collect_supervisor_output(
            owner,
            lambda line: runner.monitor.append_output(
                build_id, line
            ),
            abort_requested=lambda: (
                runner._protected_supervision_failed(
                    build_id
                )
            ),
        )

        with runner._lock:
            if runner._protected_supervision_failed(
                build_id
            ):
                raise ProcessHandleError(
                    "Supervisor control failed."
                )

            persisted = finalize_and_persist_supervisor(
                runner._process_root,
                reservation,
                owner,
            )

            report = persisted.finalized.report

            cancelled = (
                build_id in runner._cancelled
                or report.stop_reason in (
                    "cancelled", "shutdown"
                )
            )

            success = (
                persisted.publication_allowed
                and not cancelled
                and not runner._shutting_down
            )

            if cancelled:
                message = "Build cancelled."
            elif report.stop_reason == "timeout":
                message = (
                    f"Build timed out after "
                    f"{timeout_seconds} seconds."
                )
            elif report.stop_reason is not None:
                message = (
                    f"Build stopped: {report.stop_reason}."
                )
            elif report.reaped_children:
                message = (
                    "Unexpected descendant processes; "
                    "publication refused."
                )
            elif success:
                message = "Supervised build completed successfully."
            else:
                message = (
                    f"Build process exited with code "
                    f"{report.returncode}."
                )

            runner._remove_supervisor_owner(
                build_id, owner
            )

            owner.close()

            completed = runner.monitor.finish(
                build_id,
                success=success,
                cancelled=cancelled,
                message=message,
            )

            runner._session_release_ready.add(build_id)

            return completed

    except BaseException as exc:
        runner._remember_signal_failure(
            build_id, exc
        )

        try:
            with owner._lock:
                if owner.state == "released":
                    owner.request_stop("shutdown")
                elif owner.state == "registered":
                    owner.abort()

        except BaseException as cleanup:
            exc.add_note(
                f"Supervisor stop failed: {cleanup}"
            )

        try:
            if (
                owner.process is not None
                and owner.process.returncode is None
            ):
                collect_emergency_supervisor(owner)
            else:
                owner.close()

        except BaseException as cleanup:
            exc.add_note(
                f"Supervisor emergency collection failed: {cleanup}"
            )

            try:
                owner.close()
            except BaseException as close_error:
                exc.add_note(
                    f"Supervisor resource cleanup failed: {close_error}"
                )

        if owner.process is not None:
            with runner._lock:
                if owner.process.returncode is None:
                    runner._unresolved_children[
                        build_id
                    ] = owner.process

        try:
            runner.monitor.finish(
                build_id,
                success=False,
                message=(
                    "Supervisor execution failed; "
                    f"recovery required: {exc}"
                ),
            )
        except Exception:
            pass

        raise

    finally:
        with runner._lock:
            runner._cancelled.discard(build_id)
