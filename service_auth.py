"""Action 与 MCP 共用的访问认证，不向外部开放环境编辑功能。"""

import hmac
import os

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

# 访问插件的令牌与 ERP 密钥分开设置。
PLUGIN_TOKEN_ENV = "LINGEE_PLUGIN_TOKEN"
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


class ServiceAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        expected = os.environ.get(PLUGIN_TOKEN_ENV, "")
        if expected:
            provided = request.headers.get("authorization", "")
            if not hmac.compare_digest(provided.encode(), f"Bearer {expected}".encode()):
                return JSONResponse({"detail": "访问令牌缺失或不正确"}, status_code=401,
                                    headers={"WWW-Authenticate": "Bearer"})
        elif not request.client or request.client.host not in LOOPBACK_HOSTS:
            return JSONResponse({"detail": "远程使用前请设置 LINGEE_PLUGIN_TOKEN"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response
