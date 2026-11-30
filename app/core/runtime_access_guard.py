"""Fail-closed ASGI access to the managed runtime."""

from starlette.responses import JSONResponse


class RuntimeAccessGuard:
    """Reject API access without an explicitly bound runtime."""

    def __init__(self, app, *, runtime_provider):
        self.app = app
        self.runtime_provider = runtime_provider

    async def __call__(self, scope, receive, send):
        scope_type = scope["type"]
        runtime = self.runtime_provider()

        if runtime is not None:
            await self.app(scope, receive, send)
            return

        if scope_type == "lifespan":
            message = await receive()

            if message["type"] != "lifespan.startup":
                raise RuntimeError(
                    "Unexpected lifespan message."
                )

            await send({
                "type": "lifespan.startup.failed",
                "message": (
                    "Managed runtime required. "
                    "Start using python -m app."
                ),
            })
            return

        if scope_type == "websocket":
            await send({
                "type": "websocket.close",
                "code": 1013,
            })
            return

        if scope_type == "http":
            response = JSONResponse(
                status_code=503,
                content={
                    "detail": "Managed runtime required.",
                    "code": "runtime_not_bound",
                },
            )
            await response(scope, receive, send)
            return

        raise RuntimeError("Unsupported ASGI scope.")
