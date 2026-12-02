"""Runtime-bound admission for explicit repository checkout."""

from pathlib import Path
from uuid import uuid4

from app.core.build_task_registry import BuildTaskError

from app.core.runtime_recovery import (
    RuntimeRecoveryRequired,
    require_process_evidence_clear,
)

from app.services.speedy_update_supervision import (
    UpdateCleanupUnresolved,
)

from app.services.source_manager.checkout import (
    SourceCheckoutError,
)

from app.services.source_manager.nitro_url_precheck import (
    precheck_registered_repository,
)

from app.services.source_manager.nitro_checkout_runner import (
    create_persistent_checkout_runner,
)
from app.services.source_manager.nitro_repository_persistent import (
    RepositoryCleanupUnresolved,
)


class CheckoutRuntimeUnavailable(RuntimeError):
    """Protected checkout admission is unavailable."""


def checkout_with_runtime(
    runtime,
    source_id,
    *,
    checkout_operation,
):
    """Hold process admission before acquiring repository locks."""

    if runtime is None:
        raise CheckoutRuntimeUnavailable(
            "Managed runtime required."
        )

    if not callable(checkout_operation):
        raise TypeError("Invalid checkout operation.")

    runner = runtime.runner

    if (
        runner._supervised is not True
        or runner._process_root is None
    ):
        raise CheckoutRuntimeUnavailable(
            "Protected process runtime required."
        )

    def abort_requested():
        return not runtime.tasks.snapshot().accepting

    if abort_requested():
        raise CheckoutRuntimeUnavailable(
            "Build runtime is shutting down."
        )

    admission_lock = runner._lock

    if not admission_lock.acquire(blocking=False):
        raise SourceCheckoutError(
            "Process admission is temporarily busy. "
            "Retry after the active operation completes."
        )

    task_id = "repository-checkout-" + uuid4().hex
    token = None
    active = False

    try:
        if abort_requested() or runner._shutting_down:
            raise CheckoutRuntimeUnavailable(
                "Build runtime is shutting down."
            )

        require_process_evidence_clear(
            runner._process_root
        )

        try:
            token = runtime.tasks.reserve(task_id)
            runtime.tasks.activate(task_id, token)
            active = True

        except BuildTaskError as exc:
            raise CheckoutRuntimeUnavailable(
                "Repository checkout admission unavailable."
            ) from exc

        def url_precheck(source, *, preferences):
            if abort_requested():
                raise CheckoutRuntimeUnavailable(
                    "Repository checkout cancelled."
                )

            result = precheck_registered_repository(
                source,
                preferences=preferences,
                process_root=runner._process_root,
                workdir=Path(__file__).resolve().parents[3],
                admission_lock=admission_lock,
                abort_requested=abort_requested,
            )

            require_process_evidence_clear(
                runner._process_root
            )

            if abort_requested():
                raise CheckoutRuntimeUnavailable(
                    "Repository checkout cancelled."
                )

            return result

        command_runner = create_persistent_checkout_runner(
            process_root=runner._process_root,
            workdir=Path(__file__).resolve().parents[3],
            admission_lock=admission_lock,
            abort_requested=abort_requested,
        )

        result = checkout_operation(
            source_id,
            url_precheck=url_precheck,
            command_runner=command_runner,
        )

        require_process_evidence_clear(
            runner._process_root
        )

        return result

    except (
        RuntimeRecoveryRequired,
        UpdateCleanupUnresolved,
        RepositoryCleanupUnresolved,
    ) as exc:
        runtime.tasks.close_admission()

        raise CheckoutRuntimeUnavailable(
            "Persistent process recovery required."
        ) from exc

    finally:
        try:
            if active:
                runtime.tasks.finish(task_id, token)
            elif token is not None:
                runtime.tasks.abandon(task_id, token)
        finally:
            admission_lock.release()


def fetch_with_runtime(
    runtime,
    source_id,
    *,
    fetch_operation,
):
    """Run explicit fetch through protected repository admission."""

    if not callable(fetch_operation):
        raise TypeError("Invalid fetch operation.")

    def execute_fetch(
        selected_source_id,
        *,
        url_precheck,
        command_runner,
    ):
        if not callable(command_runner):
            raise CheckoutRuntimeUnavailable(
                "Protected repository command runner required."
            )

        return fetch_operation(
            selected_source_id,
            command_runner=command_runner,
        )

    return checkout_with_runtime(
        runtime,
        source_id,
        checkout_operation=execute_fetch,
    )


def prepare_with_runtime(runtime, build_id, *, prepare_operation):
    """Use the existing active preparation task and process admission."""

    if runtime is None:
        raise CheckoutRuntimeUnavailable("Managed runtime required.")

    if not callable(prepare_operation):
        raise TypeError("Invalid preparation operation.")

    runner = runtime.runner

    if (
        runner._supervised is not True
        or runner._process_root is None
    ):
        raise CheckoutRuntimeUnavailable(
            "Protected process runtime required."
        )

    def abort_requested():
        return not runtime.tasks.snapshot().accepting

    admission_lock = runner._lock

    if not admission_lock.acquire(blocking=False):
        raise SourceCheckoutError(
            "Process admission is temporarily busy."
        )

    try:
        if abort_requested() or runner._shutting_down:
            raise CheckoutRuntimeUnavailable(
                "Build runtime is shutting down."
            )

        require_process_evidence_clear(
            runner._process_root
        )

        command_runner = create_persistent_checkout_runner(
            process_root=runner._process_root,
            workdir=Path(__file__).resolve().parents[3],
            admission_lock=admission_lock,
            abort_requested=abort_requested,
        )

        result = prepare_operation(
            build_id,
            command_runner=command_runner,
        )

        require_process_evidence_clear(
            runner._process_root
        )

        return result

    except (
        RuntimeRecoveryRequired,
        UpdateCleanupUnresolved,
        RepositoryCleanupUnresolved,
    ) as exc:
        runtime.tasks.close_admission()

        raise CheckoutRuntimeUnavailable(
            "Persistent process recovery required."
        ) from exc

    finally:
        admission_lock.release()
