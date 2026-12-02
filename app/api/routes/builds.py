from app.services.nitro_settings import NitroBuildSettings
from app.services.nitro_preferences import snapshot_nitro_build_settings

import json
import logging
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException
from threading import Lock
from app.core.build_task_registry import (
    BuildTaskRegistry,
    BuildTaskError,
)
from fastapi.responses import PlainTextResponse

from app.api.schemas.build import BuildCreate
from app.services.build_engine.preflight import check_build_preflight
from app.services.build_engine.source_resolver import (
    BuildSourceError,
    resolve_build_source,
)
from app.services.build_engine.monitor import BuildLogMonitor
from app.services.build_engine.runner import BuildRunner
from app.services.build_engine.coordinator import BuildCoordinator


from app.services.build_engine.config_recovery_guard import (
    require_build_recovery_clear,
)


router = APIRouter(prefix="/api/builds", tags=["Builds"])
logger = logging.getLogger(__name__)

@router.post("/preflight")
def builds_preflight(data: BuildCreate):
    result = check_build_preflight(
        source_id=data.source_id,
        toolchain_id=data.toolchain,
    )
    return {
        "ready": result.ready,
        "source_id": result.source_id,
        "toolchain_id": result.toolchain_id,
        "errors": list(result.errors),
    }


# Eine gemeinsame Instanz erhält die Build-Historie und lädt sie beim Start.
monitor = None
coordinator = None
runner = None

# Prevent duplicate background-start requests for the same build.
_start_lock = Lock()
_pending_starts: set[str] = set()


_pending_patch_operations: set[str] = set()


# Optional registry supplied by the protected runtime.
_task_registry = None
_task_tokens = {}
_active_registry_tasks = set()


def bind_task_registry(registry):
    """Bind a registry only while API reservations are idle."""

    if (
        registry is not None
        and not isinstance(registry, BuildTaskRegistry)
    ):
        raise TypeError("Invalid build task registry.")

    global _task_registry

    with _start_lock:
        if _bound_runtime is not None:
            raise BuildTaskError(
                "Cannot replace registry of a bound runtime."
            )

        if (
            _pending_starts
            or _pending_patch_operations
            or _task_tokens
            or _active_registry_tasks
        ):
            raise BuildTaskError(
                "Cannot replace registry during active tasks."
            )

        if registry is not None:
            snapshot = registry.snapshot()

            if not snapshot.accepting or snapshot.remaining:
                raise BuildTaskError(
                    "Registry is not ready for API binding."
                )

        _task_registry = registry


# Explicit binding of the protected application runtime.
_bound_runtime = None


def get_bound_runtime():
    """Return the currently bound application runtime."""
    return _bound_runtime


def bind_runtime(runtime):
    """Bind all build services as one protected runtime."""
    from app.core.build_runtime import BuildRuntime

    global _bound_runtime
    global monitor, coordinator, runner, _task_registry

    if not isinstance(runtime, BuildRuntime):
        raise TypeError("Invalid build runtime.")

    if not isinstance(runtime.tasks, BuildTaskRegistry):
        raise TypeError("Invalid runtime task registry.")

    if any(service is None for service in (
        runtime.monitor, runtime.coordinator, runtime.runner
    )):
        raise ValueError("Incomplete build runtime.")

    if runtime.coordinator.runner is not runtime.runner:
        raise ValueError("Inconsistent runtime runner.")

    with _start_lock:
        if _bound_runtime is not None:
            raise BuildTaskError("Runtime already bound.")

        if (
            _pending_starts
            or _pending_patch_operations
            or _task_tokens
            or _active_registry_tasks
        ):
            raise BuildTaskError("API tasks are not idle.")

        snapshot = runtime.tasks.snapshot()

        if not snapshot.accepting or snapshot.remaining:
            raise BuildTaskError("Runtime is not ready.")

        monitor = runtime.monitor
        coordinator = runtime.coordinator
        runner = runtime.runner
        _task_registry = runtime.tasks
        _bound_runtime = runtime


def unbind_runtime(runtime):
    """Remove runtime services after successful task shutdown."""
    global _bound_runtime
    global monitor, coordinator, runner, _task_registry

    with _start_lock:
        if runtime is None or _bound_runtime is not runtime:
            raise BuildTaskError("Runtime binding mismatch.")

        snapshot = runtime.tasks.snapshot()

        if (
            snapshot.accepting
            or snapshot.remaining
            or _pending_starts
            or _pending_patch_operations
            or _task_tokens
            or _active_registry_tasks
        ):
            raise BuildTaskError("Runtime is not stopped.")

        _bound_runtime = None
        monitor = None
        coordinator = None
        runner = None
        _task_registry = None


def _reserve_registry_task(build_id):
    """Called under the API reservation lock."""

    if _task_registry is None:
        return True

    try:
        token = _task_registry.reserve(build_id)
    except (BuildTaskError, ValueError):
        return False

    _task_tokens[build_id] = (
        _task_registry, token
    )

    return True


def _release_registry_task(build_id):
    """Release tracking after the complete API operation."""

    entry = _task_tokens.get(build_id)

    if entry is None:
        if _task_registry is not None:
            raise BuildTaskError(
                "Missing API task reservation."
            )
        return

    registry, token = entry

    if build_id in _active_registry_tasks:
        registry.finish(build_id, token)
        _active_registry_tasks.remove(build_id)
    else:
        registry.abandon(build_id, token)

    del _task_tokens[build_id]


def _activate_registry_task(build_id):
    """Activate a reservation while holding the API lock."""

    if _task_registry is None:
        return True

    entry = _task_tokens.get(build_id)

    if entry is None:
        return False

    registry, token = entry

    try:
        registry.activate(build_id, token)
    except BuildTaskError:
        return False

    _active_registry_tasks.add(build_id)
    return True


def _background_task_token(build_id):
    with _start_lock:
        entry = _task_tokens.get(build_id)
        return entry[1] if entry is not None else None


def _activate_background_task(build_id, task_token):
    with _start_lock:
        if build_id not in _pending_starts:
            return False

        if _task_registry is None:
            return task_token is None

        entry = _task_tokens.get(build_id)

        if entry is None:
            return False

        if task_token is None or entry[1] is not task_token:
            return False

        if build_id in _active_registry_tasks:
            return False

        if not _activate_registry_task(build_id):
            _release_registry_task(build_id)
            _pending_starts.discard(build_id)
            return False

        return True


def _activate_preparation_task(build_id):
    with _start_lock:
        if build_id not in _pending_starts:
            return False

        return _activate_registry_task(build_id)


def _reserve_patch_operation(build_id: str) -> bool:
    with _start_lock:
        if (
            build_id in _pending_starts
            or build_id in _pending_patch_operations
        ):
            return False

        if not _reserve_registry_task(build_id):
            return False

        if not _activate_registry_task(build_id):
            _release_registry_task(build_id)
            return False

        _pending_patch_operations.add(build_id)
        return True


def _release_patch_operation(build_id: str) -> None:
    with _start_lock:
        if build_id in _pending_patch_operations:
            _release_registry_task(build_id)
            _pending_patch_operations.discard(build_id)


def _reserve_build_start(
    build_id: str, *, exclusive: bool = False
) -> bool:
    with _start_lock:
        if exclusive and _pending_starts:
            return False

        if (
            build_id in _pending_starts
            or build_id in _pending_patch_operations
        ):
            return False
        if not _reserve_registry_task(build_id):
            return False

        _pending_starts.add(build_id)
        return True


def _release_build_start(build_id: str) -> None:
    with _start_lock:
        if build_id in _pending_starts:
            _release_registry_task(build_id)
            _pending_starts.discard(build_id)




def _apply_reserved_nitro_features(
    build_id,
    task_token,
    preference_snapshot,
):
    """Borrow only the already activated build reservation."""

    from app.services.build_engine.nitro_feature_apply import (
        apply_nitro_features,
    )

    borrowed = False

    def reserve(requested_id):
        nonlocal borrowed

        with _start_lock:
            if (
                borrowed
                or requested_id != build_id
                or build_id not in _pending_starts
                or build_id in _pending_patch_operations
            ):
                return False

            if _task_registry is not None:
                entry = _task_tokens.get(build_id)

                if (
                    entry is None
                    or entry[0] is not _task_registry
                    or entry[1] is not task_token
                    or task_token is None
                    or build_id not in _active_registry_tasks
                ):
                    return False

            elif task_token is not None:
                return False

            borrowed = True
            return True

    def release(requested_id):
        nonlocal borrowed

        with _start_lock:
            if requested_id != build_id or not borrowed:
                raise RuntimeError(
                    "Invalid borrowed workspace reservation."
                )

            borrowed = False

    with runner._lock:
        if runner._shutting_down:
            raise ValueError("Build runner is shutting down.")

    require_build_recovery_clear(build_id)

    result = apply_nitro_features(
        build_id,
        preference_snapshot,
        access={
            "monitor": monitor,
            "workspaces": coordinator.workspaces,
            "reserve": reserve,
            "release": release,
        },
    )

    if borrowed:
        raise RuntimeError(
            "Borrowed workspace reservation not released."
        )

    require_build_recovery_clear(build_id)

    return result


def _apply_reserved_nitro_webif(
    build_id,
    task_token,
    preference_snapshot,
):
    """Borrow only the already activated build reservation."""

    from app.services.patch_manager.build_access import (
        patch_build_access,
    )
    from app.services.patch_manager.nitro_webif_transaction import (
        apply_existing_patch_webif,
    )

    enabled = bool(
        preference_snapshot.general_values()["PATCH_WEBIF"]
    )

    if not enabled:
        return False

    borrowed = False

    def reserve(requested_id):
        nonlocal borrowed

        with _start_lock:
            if (
                borrowed
                or requested_id != build_id
                or build_id not in _pending_starts
                or build_id in _pending_patch_operations
            ):
                return False

            if _task_registry is not None:
                entry = _task_tokens.get(build_id)

                if (
                    entry is None
                    or entry[0] is not _task_registry
                    or entry[1] is not task_token
                    or task_token is None
                    or build_id not in _active_registry_tasks
                ):
                    return False

            elif task_token is not None:
                return False

            borrowed = True
            return True

    def release(requested_id):
        nonlocal borrowed

        with _start_lock:
            if requested_id != build_id or not borrowed:
                raise RuntimeError(
                    "Invalid borrowed workspace reservation."
                )

            borrowed = False

    with runner._lock:
        if runner._shutting_down:
            raise ValueError("Build runner is shutting down.")

    require_build_recovery_clear(build_id)


    access = {
            "monitor": monitor,
            "workspaces": coordinator.workspaces,
            "reserve": reserve,
            "release": release,
        }

    with patch_build_access(build_id, **access) as workspace:
        with runner._lock:
            if runner._shutting_down:
                raise ValueError(
                    "Build runner is shutting down."
                )

        result = apply_existing_patch_webif(
            workspace,
            enabled=True,
        )

    if borrowed:
        raise RuntimeError(
            "Borrowed WebIf reservation was not released."
        )

    return result


def _execute_background_build(
    build_id: str,
    binary_name: str,
    qemu_diagnostics: bool = False,
    *,
    task_token=None,
    keep_debug: bool = False,
    keep_list_smargo: bool = False,
    archive_binary: bool = True,
    nitro_settings: NitroBuildSettings | None = None,
    preference_snapshot=None,
    qemu_options=None,
) -> None:
    """Build, publish on success, and release the start reservation."""
    if not _activate_background_task(build_id, task_token):
        return

    try:
        if preference_snapshot is not None:
            if preference_snapshot.build != nitro_settings:
                raise ValueError("Nitro build snapshot mismatch.")

            if preference_snapshot.features is not None:
                _apply_reserved_nitro_features(
                    build_id,
                    task_token,
                    preference_snapshot,
                )

            _apply_reserved_nitro_webif(
                build_id,
                task_token,
                preference_snapshot,
            )

            # Source configuration may have changed.
            # Derive the final name from the current workspace.
            binary_name = coordinator.binary_name(build_id)

        output_options = {}
        if nitro_settings is not None:
            output_options["nitro_settings"] = nitro_settings
        if keep_debug:
            output_options["keep_debug"] = True
        if keep_list_smargo:
            output_options["keep_list_smargo"] = True
        if not archive_binary:
            output_options["archive_binary"] = False

        if qemu_diagnostics:
            output_options["qemu_diagnostics"] = True

        if qemu_options is not None:
            output_options["qemu_options"] = dict(qemu_options)

        if preference_snapshot is not None:
            output_options["verbose"] = preference_snapshot.verbose_enabled()
            output_options["buildcmd_enabled"] = (
                preference_snapshot.buildcmd_enabled()
            )

        coordinator.execute_and_publish(
            build_id,
            binary_name,
            **output_options,
        )

        runtime = get_bound_runtime()

        if runtime is not None:
            try:
                runtime.runner.release_completed_task(build_id)
            except BaseException as exc:
                runtime.runner._remember_signal_failure(
                    build_id, exc
                )
                logger.exception(
                    "Journal release failed for build %s; "
                    "process recovery required.",
                    build_id,
                )
                raise

    except Exception as exc:
        try:
            session = monitor.get_session(build_id)
            if session["status"] == "running":
                monitor.finish(
                    build_id,
                    success=False,
                    message=f"Build execution failed: {exc}",
                )
        except Exception:
            pass
    finally:
        _release_build_start(build_id)


@router.post("/{build_id}/start", status_code=202)
def builds_start(
    build_id: str,
    background_tasks: BackgroundTasks,
    qemu_diagnostics: bool = False,
    keep_debug: bool = False,
    keep_list_smargo: bool = False,
    archive_binary: bool = True,
):
    """Queue a prepared build using only the server-generated recipe."""
    admission_lock = runner._lock

    if not admission_lock.acquire(blocking=False):
        raise HTTPException(
            status_code=409,
            detail=(
                "Process admission is temporarily busy. "
                "Retry after the active operation completes."
            ),
        )

    try:
        if runner._shutting_down:
            raise HTTPException(
                status_code=503,
                detail="Build runner is shutting down.",
            )

        runtime = get_bound_runtime()

        if runtime is not None:
            if (
                runner._signal_failures
                or runner._unresolved_children
            ):
                raise HTTPException(
                    status_code=503,
                    detail="Process recovery required.",
                )

        if runtime is not None:
            reserved = _reserve_build_start(
                build_id, exclusive=True
            )
        else:
            reserved = _reserve_build_start(build_id)

        if not reserved:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Another build task is active."
                    if runtime is not None
                    else "Build start already requested."
                ),
            )

    finally:
        admission_lock.release()

    try:
        try:
            session = monitor.get_session(build_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Build not found.",
            ) from exc

        if session["status"] != "running":
            raise HTTPException(
                status_code=409,
                detail="Build session is not running.",
            )

        if not session.get("workspace_path"):
            raise HTTPException(
                status_code=409,
                detail="Build workspace is not prepared.",
            )

        try:
            require_build_recovery_clear(build_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=409,
                detail=str(exc)[:2048],
            ) from exc

        result = coordinator.preflight(build_id)
        if not result.ready:
            raise HTTPException(
                status_code=409,
                detail="Build preflight failed: " + "; ".join(result.errors),
            )

        try:
            from app.services.nitro_preferences import snapshot_nitro_preferences

            preference_snapshot = snapshot_nitro_preferences()

            nitro_settings = (
                preference_snapshot.build
                if preference_snapshot is not None
                else None
            )

            if preference_snapshot is not None:
                publication = preference_snapshot.publication_options()

                keep_debug = publication["keep_debug"]
                keep_list_smargo = publication["keep_list_smargo"]
                archive_binary = publication["archive_binary"]
        except RuntimeError as exc:
            raise HTTPException(
                status_code=503,
                detail=str(exc),
            ) from exc

        try:
            binary_name = coordinator.binary_name(build_id)
            coordinator.recipe(
                build_id,
                **({'nitro_settings': nitro_settings}
                   if nitro_settings is not None else {}),
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=409,
                detail=str(exc),
            ) from exc
        task_token = _background_task_token(build_id)
        task_kwargs = (
            {"task_token": task_token}
            if task_token is not None else {}
        )

        if nitro_settings is not None:
            task_kwargs["nitro_settings"] = nitro_settings

        if preference_snapshot is not None:
            qemu_options = preference_snapshot.qemu_options()
            qemu_diagnostics = qemu_options["enabled"]
            task_kwargs["qemu_options"] = qemu_options

        if preference_snapshot is not None:
            task_kwargs["preference_snapshot"] = (
                preference_snapshot
            )

        if keep_debug:
            task_kwargs["keep_debug"] = True
        if keep_list_smargo:
            task_kwargs["keep_list_smargo"] = True
        if not archive_binary:
            task_kwargs["archive_binary"] = False

        if qemu_diagnostics:
            background_tasks.add_task(
                _execute_background_build,
                build_id,
                binary_name,
                True,
                **task_kwargs,
            )
        else:
            background_tasks.add_task(
                _execute_background_build,
                build_id,
                binary_name,
                **task_kwargs,
            )

        return {
            "build_id": build_id,
            "start_accepted": True,
        }
    except BaseException:
        _release_build_start(build_id)
        raise


@router.post("/{build_id}/prepare")
def builds_prepare(build_id: str):
    """Run preflight and create an isolated build workspace."""

    if not _reserve_build_start(build_id):
        raise HTTPException(
            status_code=409,
            detail="Build workspace is busy.",
        )

    try:
        if not _activate_preparation_task(build_id):
            raise HTTPException(
                status_code=503,
                detail="Build runtime is shutting down.",
            )

        runtime = get_bound_runtime()

        if runtime is None:
            session = coordinator.prepare(build_id)
        else:
            from app.services.source_manager.nitro_checkout_runtime import (
                CheckoutRuntimeUnavailable,
                prepare_with_runtime,
            )
            from app.services.source_manager.checkout import (
                SourceCheckoutError,
            )

            try:
                session = prepare_with_runtime(
                    runtime,
                    build_id,
                    prepare_operation=coordinator.prepare,
                )
            except CheckoutRuntimeUnavailable as exc:
                raise HTTPException(
                    status_code=503,
                    detail=str(exc),
                ) from exc
            except SourceCheckoutError as exc:
                raise HTTPException(
                    status_code=409,
                    detail=str(exc),
                ) from exc
        return _public_session(session)

    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Build not found.",
        ) from exc

    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail="Build workspace preparation failed.",
        ) from exc

    finally:
        _release_build_start(build_id)


def _public_session(session: dict) -> dict:
    """Do not expose internal filesystem paths through the API."""
    return {
        **{
            key: value
            for key, value in session.items()
            if key not in {"log_file", "metadata_file", "workspace_path"}
        },
        "workspace_prepared": bool(session.get("workspace_path")),
    }


@router.get("")
def builds_list():
    return [
        _public_session(session)
        for session in monitor.list_sessions()
    ]


@router.post("", status_code=201)
def builds_create(data: BuildCreate):
    if data.source_id is not None:
        try:
            resolve_build_source(data.source_id)
        except BuildSourceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    try:
        session = monitor.create_session(
            name=data.name,
            toolchain=data.toolchain,
            **({'source_id': data.source_id} if data.source_id is not None else {}),
        )
        return _public_session(session)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Build session could not be created: {exc}",
        ) from exc


@router.get("/{build_id}")
def builds_detail(build_id: str):
    try:
        return _public_session(monitor.get_session(build_id))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Build not found.") from exc


@router.get("/{build_id}/qemu-diagnostics")
def builds_qemu_diagnostics(build_id: str):
    """Return a saved passive QEMU diagnosis without executing QEMU."""
    try:
        session = monitor.get_session(build_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Build not found.",
        ) from exc

    if session.get("publication_status") != "published":
        raise HTTPException(
            status_code=404,
            detail="QEMU diagnostics not found.",
        )

    # The build ID comes from the monitor's existing session registry.
    # Still enforce a safe filename before accessing the filesystem.
    if (
        not isinstance(build_id, str)
        or not build_id
        or not all(c in "0123456789abcdef" for c in build_id)
    ):
        raise HTTPException(
            status_code=404,
            detail="QEMU diagnostics not found.",
        )

    report_path = (
        monitor.log_dir / "qemu_diagnostics" / f"{build_id}.json"
    )

    if report_path.is_symlink() or not report_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="QEMU diagnostics not found.",
        )

    try:
        report = json.loads(
            report_path.read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=500,
            detail="QEMU diagnostics could not be read.",
        ) from exc

    if (
        not isinstance(report, dict)
        or report.get("build_id") != build_id
        or report.get("binary_name") != session.get("published_binary")
    ):
        raise HTTPException(
            status_code=500,
            detail="QEMU diagnostics report is invalid.",
        )

    return report


@router.get("/{build_id}/log", response_class=PlainTextResponse)
def builds_log(build_id: str):
    try:
        monitor.get_session(build_id)
        return monitor.read_log(build_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Build not found.") from exc
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Build log could not be read: {exc}",
        ) from exc



@router.post("/{build_id}/cancel", status_code=202)
def builds_cancel(build_id: str):
    try:
        monitor.get_session(build_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Build not found.",
        ) from exc

    if not runner.cancel(build_id):
        raise HTTPException(
            status_code=409,
            detail="Build has no cancellable process.",
        )

    return {
        "build_id": build_id,
        "cancel_requested": True,
    }


from pydantic import BaseModel, ConfigDict, Field

from app.core import config
from app.api.routes.patches import PatchSelectionRequest

from app.services.patch_manager.build_preview import (
    preview_build_patches,
)
from app.services.patch_manager.build_access import (
    PatchBuildAccessError,
)
from app.services.patch_manager.service import (
    PatchManagerError,
)
from app.services.patch_manager.process_runner import (
    run_patch_process,
)


class BuildPatchPreviewRequest(PatchSelectionRequest):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    webif: bool | None = None

    timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        le=120,
        allow_inf_nan=False,
    )


@router.post("/{build_id}/patches/preview")
def builds_patch_preview(
    build_id: str,
    payload: BuildPatchPreviewRequest,
):
    """Preview selected patches in an isolated build workspace."""

    try:
        return preview_build_patches(
            build_id,
            config.PATCH_DIR,
            [
                item.model_dump()
                for item in payload.patches
            ],
            monitor=monitor,
            workspaces=coordinator.workspaces,
            reserve=_reserve_patch_operation,
            release=_release_patch_operation,
            runner=run_patch_process,
            webif=_resolve_patch_webif(payload.webif),
            timeout_seconds=payload.timeout_seconds,
        )

    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Build not found.",
        ) from exc

    except PatchBuildAccessError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except (ValueError, OSError, PatchManagerError) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc)[:2048],
        ) from exc


from app.services.patch_manager.backed_apply import (
    apply_build_patches_with_backup,
)
from app.services.patch_manager.transaction import (
    PatchTransactionError,
)


@router.post("/{build_id}/patches/apply")
def builds_patch_apply(
    build_id: str,
    payload: BuildPatchPreviewRequest,
):
    """Apply selected patches with a mandatory verified backup."""

    try:
        return apply_build_patches_with_backup(
            build_id,
            config.PATCH_DIR,
            [
                item.model_dump()
                for item in payload.patches
            ],
            backup_dir=config.BACKUP_DIR / "patches",
            monitor=monitor,
            workspaces=coordinator.workspaces,
            reserve=_reserve_patch_operation,
            release=_release_patch_operation,
            runner=run_patch_process,
            webif=_resolve_patch_webif(payload.webif),
            timeout_seconds=payload.timeout_seconds,
        )

    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Build not found.",
        ) from exc

    except PatchBuildAccessError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except (
        ValueError,
        OSError,
        PatchManagerError,
        PatchTransactionError,
    ) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc)[:2048],
        ) from exc


from app.services.patch_manager.build_restore import (
    restore_build_workspace,
)
from app.services.patch_manager.backup import (
    PatchBackupError,
)


class BuildPatchRestoreRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    publish: bool = False


@router.post("/{build_id}/patches/restore")
def builds_patch_restore(
    build_id: str,
    payload: BuildPatchRestoreRequest,
):
    """Preview or restore the assigned original backup."""

    try:
        return restore_build_workspace(
            build_id,
            backup_dir=config.BACKUP_DIR / "patches",
            monitor=monitor,
            workspaces=coordinator.workspaces,
            reserve=_reserve_patch_operation,
            release=_release_patch_operation,
            publish=payload.publish,
        )

    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Build not found.",
        ) from exc

    except PatchBuildAccessError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except (
        ValueError,
        OSError,
        PatchBackupError,
        PatchManagerError,
        PatchTransactionError,
    ) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc)[:2048],
        ) from exc


from app.services.patch_manager.build_repatch import (
    repatch_build_workspace,
)


class BuildRepatchRequest(BuildPatchPreviewRequest):
    publish: bool = False


@router.post("/{build_id}/patches/repatch")
def builds_patch_repatch(
    build_id: str,
    payload: BuildRepatchRequest,
):
    """Preview or replace the active patch combination."""

    try:
        return repatch_build_workspace(
            build_id,
            config.PATCH_DIR,
            [
                item.model_dump()
                for item in payload.patches
            ],
            backup_dir=config.BACKUP_DIR / "patches",
            monitor=monitor,
            workspaces=coordinator.workspaces,
            reserve=_reserve_patch_operation,
            release=_release_patch_operation,
            runner=run_patch_process,
            webif=_resolve_patch_webif(payload.webif),
            timeout_seconds=payload.timeout_seconds,
            publish=payload.publish,
        )

    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Build not found.",
        ) from exc

    except PatchBuildAccessError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except (
        ValueError,
        OSError,
        PatchManagerError,
        PatchTransactionError,
    ) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc)[:2048],
        ) from exc


# Standalone Configuration Studio API.

from pydantic import (
    BaseModel as ConfigurationBaseModel,
    ConfigDict as ConfigurationConfigDict,
    Field as ConfigurationField,
    StrictBool as ConfigurationStrictBool,
)

from app.services.build_engine.config_studio import (
    inspect_configuration_studio,
    preview_configuration_studio,
)

from app.services.build_engine.config_editor import (
    ConfigEditorError,
)

from app.services.patch_manager.build_access import (
    PatchBuildAccessError,
)

from app.services.patch_manager.workspace_lock import (
    WorkspaceBusyError,
)

from app.services.patch_manager.transaction import (
    PatchTransactionError,
)


class ConfigurationPreviewRequest(ConfigurationBaseModel):
    model_config = ConfigurationConfigDict(
        extra="forbid",
        strict=True,
    )

    changes: dict[str, ConfigurationStrictBool] = (
        ConfigurationField(max_length=512)
    )

    expected_sha256: str = ConfigurationField(
        pattern=r"^[0-9a-f]{64}$",
    )

    expected_rules_sha256: str = ConfigurationField(
        pattern=r"^[0-9a-f]{64}$",
    )

    expected_recipe_sha256: str | None = ConfigurationField(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )

    configured_flags: list[str] = ConfigurationField(
        default_factory=list,
        max_length=512,
    )

    use_compress: ConfigurationStrictBool = False


def _configuration_studio_access():
    return {
        "monitor": monitor,
        "workspaces": coordinator.workspaces,
        "reserve": _reserve_patch_operation,
        "release": _release_patch_operation,
    }


def _execute_configuration_request(function, *args, **kwargs):
    try:
        return function(
            *args,
            **kwargs,
            **_configuration_studio_access(),
        )

    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Build not found.",
        ) from exc

    except (
        PatchBuildAccessError,
        WorkspaceBusyError,
    ) as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc)[:2048],
        ) from exc

    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=422,
            detail="Workspace configuration files missing.",
        ) from exc

    except (
        ConfigEditorError,
        PatchTransactionError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc)[:2048],
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=503,
            detail="Configuration workspace unavailable.",
        ) from exc


@router.get("/{build_id}/configuration")
def configuration_studio_inspect(build_id: str):
    return _execute_configuration_request(
        inspect_configuration_studio,
        build_id,
    )


@router.post("/{build_id}/configuration/preview")
def configuration_studio_preview(
    build_id: str,
    payload: ConfigurationPreviewRequest,
):
    return _execute_configuration_request(
        preview_configuration_studio,
        build_id,
        payload.changes,
        expected_sha256=payload.expected_sha256,
        expected_rules_sha256=payload.expected_rules_sha256,
        expected_recipe_sha256=payload.expected_recipe_sha256,
        configured_flags=payload.configured_flags,
        use_compress=payload.use_compress,
    )


from app.services.build_engine.config_apply import (
    apply_configuration,
)

from app.services.build_engine.config_atomic_writer import (
    ConfigurationRecoveryRequired,
)

from app.services.toolchain_manager.build_access import (
    ToolchainBuildAccessError,
)


class ConfigurationApplyRequest(ConfigurationBaseModel):
    model_config = ConfigurationConfigDict(
        extra="forbid",
        strict=True,
    )

    changes: dict[str, ConfigurationStrictBool] = (
        ConfigurationField(max_length=512)
    )

    expected_sha256: str = ConfigurationField(
        pattern=r"^[0-9a-f]{64}$",
    )

    expected_rules_sha256: str = ConfigurationField(
        pattern=r"^[0-9a-f]{64}$",
    )

    expected_recipe_sha256: str = ConfigurationField(
        pattern=r"^[0-9a-f]{64}$",
    )

    expected_candidate_sha256: str = ConfigurationField(
        pattern=r"^[0-9a-f]{64}$",
    )

    use_compress: ConfigurationStrictBool = False


@router.post("/{build_id}/configuration/apply")
def builds_configuration_apply(
    build_id: str,
    payload: ConfigurationApplyRequest,
):
    """Apply a server-validated configuration with a verified backup."""

    try:
        return apply_configuration(
            build_id,
            backup_dir=config.BACKUP_DIR / "configuration",
            **payload.model_dump(),
            **_configuration_studio_access(),
        )

    except ConfigurationRecoveryRequired as exc:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "configuration_recovery_required",
                "message": str(exc)[:2048],
                "recovery_required": True,
                "workspace_modified": True,
            },
        ) from exc

    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Build not found.",
        ) from exc

    except (
        PatchBuildAccessError,
        WorkspaceBusyError,
        ToolchainBuildAccessError,
    ) as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc)[:2048],
        ) from exc

    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=422,
            detail="Configuration files unavailable.",
        ) from exc

    except (ConfigEditorError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc)[:2048],
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=503,
            detail="Configuration storage unavailable.",
        ) from exc


# Configuration Backup Center

from app.services.build_engine.config_backup_catalog import (
    list_configuration_backups,
)

from app.services.build_engine.config_backup_compare import (
    compare_configuration_backup,
)

from app.services.build_engine.config_restore import (
    restore_configuration_backup,
)


class ConfigurationRestoreRequest(ConfigurationBaseModel):
    model_config = ConfigurationConfigDict(
        extra="forbid",
        strict=True,
    )

    expected_sha256: str = ConfigurationField(
        pattern=r"^[0-9a-f]{64}$",
    )

    expected_rules_sha256: str = ConfigurationField(
        pattern=r"^[0-9a-f]{64}$",
    )

    expected_recipe_sha256: str = ConfigurationField(
        pattern=r"^[0-9a-f]{64}$",
    )

    expected_candidate_sha256: str = ConfigurationField(
        pattern=r"^[0-9a-f]{64}$",
    )


def _execute_configuration_backup_request(operation):
    try:
        return operation()

    except ConfigurationRecoveryRequired as exc:
        raise HTTPException(
            status_code=500,
            detail={
                "code": "configuration_recovery_required",
                "message": str(exc)[:2048],
                "recovery_required": True,
                "workspace_modified": True,
            },
        ) from exc

    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="Build not found.",
        ) from exc

    except (
        PatchBuildAccessError,
        WorkspaceBusyError,
        ToolchainBuildAccessError,
    ) as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc)[:2048],
        ) from exc

    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail="Configuration backup or files unavailable.",
        ) from exc

    except (ConfigEditorError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc)[:2048],
        ) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=503,
            detail="Configuration storage unavailable.",
        ) from exc


@router.get("/{build_id}/configuration/backups")
def builds_configuration_backups(build_id: str):
    return _execute_configuration_backup_request(
        lambda: list_configuration_backups(
            config.BACKUP_DIR / "configuration",
            build_id,
        )
    )


@router.get(
    "/{build_id}/configuration/backups/{backup_id}/compare"
)
def builds_configuration_backup_compare(
    build_id: str,
    backup_id: str,
):
    return _execute_configuration_backup_request(
        lambda: compare_configuration_backup(
            build_id,
            backup_id,
            backup_dir=config.BACKUP_DIR / "configuration",
            **_configuration_studio_access(),
        )
    )


@router.post(
    "/{build_id}/configuration/backups/{backup_id}/restore"
)
def builds_configuration_backup_restore(
    build_id: str,
    backup_id: str,
    payload: ConfigurationRestoreRequest,
):
    return _execute_configuration_backup_request(
        lambda: restore_configuration_backup(
            build_id,
            backup_id,
            backup_dir=config.BACKUP_DIR / "configuration",
            **payload.model_dump(),
            **_configuration_studio_access(),
        )
    )


def _resolve_patch_webif(
    requested: bool | None,
) -> bool:
    """Resolve S3 defaults before starting a patch transaction."""

    from app.services.patch_manager.nitro_webif import (
        resolve_webif_setting,
    )

    try:
        return resolve_webif_setting(requested)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail="Invalid stored S3 patch preferences.",
        ) from exc

