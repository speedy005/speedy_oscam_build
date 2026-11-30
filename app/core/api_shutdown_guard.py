"""Track complete ASGI requests during runtime shutdown."""

from uuid import uuid4

from starlette.responses import JSONResponse

from app.core.build_task_registry import BuildTaskError


class APIShutdownGuard:
    """Track requests using the protected runtime registry."""

    def __init__(self, app, *, registry_provider):
        self.app = app
        self.registry_provider = registry_provider

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        registry = self.registry_provider()

        # Compatibility mode until protected launcher binding.
        if registry is None:
            await self.app(scope, receive, send)
            return

        task_id = "request:" + uuid4().hex

        try:
            token = registry.reserve(task_id)
        except BuildTaskError:
            await self._reject(scope, receive, send)
            return

        try:
            registry.activate(task_id, token)
        except BuildTaskError:
            registry.abandon(task_id, token)
            await self._reject(scope, receive, send)
            return

        try:
            await self.app(scope, receive, send)
        except Exception:
            registry.finish(task_id, token)
            raise
        except BaseException:
            # Cancellation is not proof that offloaded work ended.
            # Preserve the active entry and block clean shutdown.
            registry.close_admission()
            raise
        else:
            registry.finish(task_id, token)

    @staticmethod
    async def _reject(scope, receive, send):
        if scope["type"] == "websocket":
            await send({
                "type": "websocket.close",
                "code": 1013,
            })
            return

        response = JSONResponse(
            status_code=503,
            content={
                "detail": "Build runtime is shutting down.",
                "code": "runtime_shutting_down",
            },
            headers={"Retry-After": "5"},
        )

        await response(scope, receive, send)
