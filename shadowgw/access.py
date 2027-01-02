"""Single-operator boundary for private deployments behind HTTPS."""
import base64
import os
from secrets import compare_digest

from starlette.responses import JSONResponse


class OperatorAccess:
    def __init__(self, app):
        self.app = app
        self.password = os.environ.get("SHADOWGW_OPERATOR_PASSWORD", "")
        mode = os.environ.get("SHADOWGW_ENV", "local")
        if mode not in {"local", "production"}:
            raise ValueError("Unknown SHADOWGW_ENV")
        if (mode == "production" or self.password) and len(self.password.strip()) < 32:
            raise ValueError("Set a random SHADOWGW_OPERATOR_PASSWORD of at least 32 characters")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        if self.password:
            expected = b"Basic " + base64.b64encode(("operator:" + self.password).encode())
            if not compare_digest(headers.get(b"authorization", b""), expected):
                return await JSONResponse(
                    {"error": "authentication required"}, 401,
                    headers={"WWW-Authenticate": 'Basic realm="Operator", charset="UTF-8"'},
                )(scope, receive, send)
        if scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            origin = headers.get(b"origin")
            host = headers.get(b"host", b"")
            if origin and origin != scope["scheme"].encode() + b"://" + host:
                return await JSONResponse({"error": "origin mismatch"}, 403)(scope, receive, send)
        await self.app(scope, receive, send)
