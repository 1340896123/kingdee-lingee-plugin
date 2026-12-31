"""给 ChatGPT GPT Action 使用的 HTTP 包装层。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from server import call_interface, call_erp_tool, get_connection_diagnosis, list_environments, list_erp_apis, list_erp_tools, list_interfaces
from service_auth import ServiceAuthMiddleware


# 服务名称固定在 OpenAPI 文档和 ChatGPT Action 展示名称中。
APP_TITLE = "金蝶灵基接口接入"


app = FastAPI(title=APP_TITLE, version="1.1.0")
app.add_middleware(ServiceAuthMiddleware)


@app.exception_handler(ValueError)
async def invalid_request(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=422)


class CallRequest(BaseModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = Field(description="HTTP 请求方式")
    path: str = Field(description="接口路径，例如 /work/auth/bootstrap")
    query: dict[str, str] | None = None
    body: dict[str, Any] | list[Any] | None = None


class ERPToolRequest(BaseModel):
    # MCP 工具名称及参数来自远端目录，不将密钥作为工具参数。
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


@app.get("/environments")
def environments() -> dict[str, Any]:
    return list_environments()


@app.get("/interfaces")
def interfaces(group: str = Query(default="all")) -> dict[str, Any]:
    return list_interfaces(group)


@app.get("/diagnosis")
def diagnosis() -> dict[str, Any]:
    return get_connection_diagnosis()


@app.get("/erp-tools")
async def erp_tools() -> dict[str, Any]:
    return await list_erp_tools()


@app.get("/erp-apis")
def erp_apis(appid_number: str, page_no: int = Query(1, ge=1),
             page_size: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    return list_erp_apis(appid_number, page_no, page_size)


@app.post("/erp-call")
async def erp_call(request: ERPToolRequest) -> dict[str, Any]:
    return await call_erp_tool(request.name, request.arguments)


@app.post("/call")
def call(request: CallRequest) -> dict[str, Any]:
    return call_interface(request.method, request.path, request.query, request.body)
