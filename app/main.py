from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from app.core.api_shutdown_guard import (
    APIShutdownGuard,
)
from app.core.runtime_access_guard import RuntimeAccessGuard
from app.core.recovery_status import inspect_runtime_status
from app.api.routes import builds as build_routes

from app.api.routes.sources import router as sources_router
from app.api.routes.builds import router as builds_router
from app.api.routes.settings import router as settings_router
from app.api.routes.translations import router as translations_router
from app.api.routes.toolchains import router as toolchains_router
from app.api.routes.patches import router as patches_router
from app.api.routes.patch_profiles import router as patch_profiles_router

from app.services.dependency_installer import create_installation_preview
from app.services.system_check import run_system_check
from app.services.toolchain_catalog import list_toolchains

from app.core.version import APP_VERSION

from app.core.config import (
    API_TITLE,
    API_VERSION,
    PROJECT_ROOT,
    ensure_runtime_dirs,
)


FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Cancel active builds during normal API server shutdown."""
    from app.services.speedy_update_runtime_startup import (
        SpeedyUpdateRuntimeStartup,
    )

    update_check = SpeedyUpdateRuntimeStartup(
        build_routes.get_bound_runtime()
    )
    app.state.speedy_update = update_check

    try:
        await update_check.start()
        yield
    finally:
        try:
            if build_routes.get_bound_runtime() is None:
                if build_routes.runner is not None:
                    build_routes.runner.shutdown()
            else:
                build_routes.get_bound_runtime().tasks.close_admission()

        finally:
            await update_check.close()

app = FastAPI(
    title=API_TITLE,
    version=API_VERSION,
    description="API for Speedy OSCam Build.",
    lifespan=lifespan,
)

app.add_middleware(
    APIShutdownGuard,
    registry_provider=lambda: build_routes._task_registry,
)


def runtime_access_provider():
    """Expose only a bound runtime accepting new work."""
    runtime = build_routes.get_bound_runtime()

    if runtime is None:
        return None

    if not runtime.tasks.snapshot().accepting:
        return None

    return runtime


app.add_middleware(
    RuntimeAccessGuard,
    runtime_provider=lambda: runtime_access_provider(),
)


# Frontend und statische Dateien
app.mount(
    "/static",
    StaticFiles(directory=FRONTEND_DIR),
    name="static",
)


@app.get("/", include_in_schema=False)
def frontend():
    return FileResponse(FRONTEND_DIR / "index.html")


# API-Routen
app.include_router(sources_router)
app.include_router(builds_router)
app.include_router(settings_router)
app.include_router(translations_router)
app.include_router(toolchains_router)
app.include_router(patches_router)
app.include_router(patch_profiles_router)


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "service": API_TITLE,
        "version": API_VERSION,
    }


@app.get("/api/backend")
def backend_status():
    ensure_runtime_dirs()

    return {
        "status": "available",
        "backend": "Speedy OSCam Build",
        "version": APP_VERSION,
        "api_version": API_VERSION,
        "path": str(PROJECT_ROOT),
    }

@app.get("/api/system/check")
def system_check():
    return run_system_check()


@app.get("/api/toolchains")
def toolchains():
    try:
        items = list_toolchains()
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Cannot read toolchain catalog: {exc}",
        )

    return {
        "total": len(items),
        "installed": sum(item["installed"] for item in items),
        "not_installed": sum(not item["installed"] for item in items),
        "toolchains": [
            {key: value for key, value in item.items() if key != "config"}
            for item in items
        ],
    }


@app.get("/api/toolchains/{toolchain_id}")
def toolchain_detail(toolchain_id: str):
    try:
        items = list_toolchains()
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Cannot read toolchain catalog: {exc}",
        )

    for item in items:
        if item["id"] == toolchain_id:
            return {
                key: value
                for key, value in item.items()
                if key != "config"
            }

    raise HTTPException(
        status_code=404,
        detail=f"Toolchain '{toolchain_id}' not found",
    )


@app.get("/api/setup/status")
def setup_status():
    result = run_system_check()
    return {
        "setup_required": result["status"] != "ok",
        "system": result,
    }


@app.get("/api/setup/install-preview")
def setup_install_preview():
    result = run_system_check()
    return create_installation_preview(result)


@app.get("/api/recovery/status")
def recovery_status():
    """Read-only protected runtime diagnostics."""

    runtime = build_routes.get_bound_runtime()

    if runtime is None:
        raise HTTPException(
            status_code=503,
            detail="Managed runtime required.",
        )

    return inspect_runtime_status(runtime)


@app.get("/api/speedy-update/status")
def speedy_update_status():
    """Return cached update status without network access."""
    from app.services.speedy_update_startup import _status

    controller = getattr(
        app.state, "speedy_update", None
    )

    if controller is None:
        return _status("not_checked")

    return controller.status()
