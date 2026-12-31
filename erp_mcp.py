"""通过官方 MCP Python SDK 读取目录和调用工具，兼容 HTTP 与 SSE。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import timedelta
from urllib.parse import urlsplit

import anyio
import httpx
import jsonschema
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client

from environments import checked_url
from erp_client import access_token, redact

# 整次 MCP 操作限时 30 秒，目录最多读取 20 页。
MCP_TIMEOUT_SECONDS = 30
MAX_TOOL_PAGES = 20


async def reject_auth_error(response: httpx.Response) -> None:
    # 部分 ERP 把鉴权失败放在 HTTP 200 中，且返回了错误的 JSON-RPC id。
    # 先识别标准错误对象，避免 SDK 等待一个永远匹配不到的响应。
    if "application/json" not in response.headers.get("content-type", "").lower():
        return
    await response.aread()
    try:
        data = response.json()
    except ValueError:
        return
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict) and error.get("code") == -32001:
        raise ValueError("MCP 服务拒绝了当前凭证（-32001），请确认 MCP 专用令牌及服务授权；HTTP 用户令牌不一定适用于该 MCP")


def _headers(profile: dict) -> dict[str, str]:
    address = profile.get("mcp_url", "")
    if not address:
        raise ValueError("尚未配置 ERP MCP 地址。HTTP 接口可用不代表 MCP 已启用，请填写管理员提供的 MCP 服务地址")
    checked_url(address)
    if profile.get("mcp_token"):
        return {"Authorization": f"Bearer {profile['mcp_token']}"}
    base, target = httpx.URL(profile["base_url"]), httpx.URL(address)
    same_environment = ((base.scheme, base.host, base.port) == (target.scheme, target.host, target.port)
                        and (target.path == base.path.rstrip("/") or target.path.startswith(base.path.rstrip("/") + "/")))
    # 只有环境自己的 MCP 才可接收 ERP 凭证；独立 MCP 使用专用令牌。
    if same_environment:
        token = access_token(profile)
        return {"Authorization": f"Bearer {token}", "access_token": token, "accesstoken": token,
                **({"x-acgw-identity": profile["gateway_identity"]} if profile.get("gateway_identity") else {})}
    return {}


def _describe_error(exc: BaseException, profile: dict) -> str:
    if isinstance(exc, BaseExceptionGroup):
        return "; ".join(dict.fromkeys(_describe_error(child, profile) for child in exc.exceptions))
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "连接超时，请检查 MCP 地址及服务状态"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"MCP 服务返回 HTTP {exc.response.status_code}，请检查地址及令牌权限"
    if isinstance(exc, httpx.RequestError):
        return f"无法连接 MCP（{type(exc).__name__}），请检查网络、端口和证书"
    detail = redact(str(exc), profile)
    # 错误文本可能包含请求 URL，查询参数不向模型和页面显示。
    address = profile.get("mcp_url", "")
    if address:
        detail = detail.replace(address, urlsplit(address).path)
    return detail[:450] or type(exc).__name__


@asynccontextmanager
async def session_for(profile: dict):
    headers = await anyio.to_thread.run_sync(_headers, profile)
    try:
        with anyio.fail_after(MCP_TIMEOUT_SECONDS):
            if profile.get("mcp_transport", "streamable-http") == "sse":
                def direct_client(headers=None, timeout=None, auth=None):
                    return httpx.AsyncClient(headers=headers, timeout=timeout or 12, auth=auth,
                                             follow_redirects=False, trust_env=False,
                                             event_hooks={"response": [reject_auth_error]})
                async with sse_client(profile["mcp_url"], headers=headers, timeout=12,
                                      sse_read_timeout=MCP_TIMEOUT_SECONDS,
                                      httpx_client_factory=direct_client) as (read, write):
                    async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=20)) as session:
                        await session.initialize()
                        yield session
            else:
                async with httpx.AsyncClient(headers=headers, timeout=12, follow_redirects=False,
                                             trust_env=False, event_hooks={"response": [reject_auth_error]}) as client:
                    async with streamable_http_client(profile["mcp_url"], http_client=client) as (read, write, _):
                        async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=20)) as session:
                            await session.initialize()
                            yield session
    except Exception as exc:
        raise ValueError("ERP MCP 操作失败：" + _describe_error(exc, profile)) from None


async def tools_in_session(session: ClientSession) -> tuple[list, bool]:
    tools, cursor, seen = [], None, set()
    for _ in range(MAX_TOOL_PAGES):
        page = await session.list_tools(cursor=cursor)
        tools.extend(page.tools)
        cursor = page.nextCursor
        if not cursor:
            return tools, False
        if cursor in seen:
            raise ValueError("MCP 返回了重复的分页游标，请检查远端工具目录")
        seen.add(cursor)
    return tools, bool(cursor)


async def list_tools(profile: dict) -> dict:
    async with session_for(profile) as session:
        tools, more = await tools_in_session(session)
        return {"environment": profile["name"], "tools": [
            {"name": tool.name, "description": tool.description, "input_schema": tool.inputSchema,
             "annotations": tool.annotations.model_dump(by_alias=True, exclude_none=True) if tool.annotations else {}}
            for tool in tools
        ], "has_more": more}


async def call_tool(profile: dict, name: str, arguments: dict, *, allow_write: bool) -> dict:
    async with session_for(profile) as session:
        tools, _ = await tools_in_session(session)
        tool = next((tool for tool in tools if tool.name == name), None)
        if tool is None:
            raise ValueError(f"ERP MCP 目录中没有工具 {name}，请先读取工具目录")
        annotations = tool.annotations
        if not allow_write and not (annotations and annotations.readOnlyHint is True
                                    and annotations.destructiveHint is False):
            raise ValueError("该 MCP 工具未明确声明为只读。需要执行时在服务端设置 LINGEE_ALLOW_WRITE=true")
        try:
            jsonschema.validate(arguments, tool.inputSchema)
        except jsonschema.ValidationError as exc:
            # 不返回原始参数，避免参数中的业务数据或凭证出现在错误提示中。
            location = ".".join(map(str, exc.absolute_path)) or "入参"
            raise ValueError(f"工具参数 {location} 不符合接口要求（{exc.validator}）") from None
        result = await session.call_tool(name, arguments)
        return redact(result.model_dump(mode="json", by_alias=True, exclude_none=True), profile)
