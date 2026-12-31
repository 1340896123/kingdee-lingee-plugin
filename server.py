"""金蝶灵基接口目录和只读调用适配器。

环境管理页保存的启用项用于后续请求。首次保存之前兼容原有进程环境变量。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from environments import AI_SUITE, active_profile, list_profiles, select_profile
from environment_settings import ensure_settings_server, local_settings_enabled, require_local_settings
from erp_client import access_token, list_apis, redact, request_api, resolve_url
from erp_mcp import list_tools as remote_list_tools, call_tool as remote_call_tool
from service_auth import ServiceAuthMiddleware


# 接口目录文件名固定在插件目录内，便于部署时审计和替换。
INVENTORY_FILE = Path(__file__).with_name("api_inventory.json")
# 默认请求超时时间固定为 30 秒，避免 ChatGPT 工具长时间无响应。
REQUEST_TIMEOUT_SECONDS = 30.0
# 只有显式打开后才允许调用 POST、PUT、PATCH、DELETE。
ALLOW_WRITE_ENV = "LINGEE_ALLOW_WRITE"


mcp = FastMCP("金蝶灵基接口接入", stateless_http=True, json_response=True, log_level="WARNING")


def load_inventory() -> dict[str, Any]:
    return json.loads(INVENTORY_FILE.read_text(encoding="utf-8"))


def connection() -> tuple[str, str]:
    managed, profile = active_profile(include_credentials=True)
    if managed:
        if profile is None:
            raise ValueError("请先在 ERP 环境管理页启用一个环境")
        if profile["environment_type"] == AI_SUITE:
            return profile["base_url"], access_token(profile)
        base = profile["base_url"]
        token = profile["bearer_token"]
    else:
        base = os.environ.get("LINGEE_BASE_URL", "").strip().rstrip("/")
        token = os.environ.get("LINGEE_BEARER_TOKEN", "").strip()
    if not base:
        raise ValueError("请先设置 LINGEE_BASE_URL 或在管理页启用环境")
    parsed = urlparse(base)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("LINGEE_BASE_URL 必须是完整的 http 或 https 地址")
    if not token:
        raise ValueError("请先设置 LINGEE_BEARER_TOKEN")
    return base, token


def allow_write() -> bool:
    return os.environ.get(ALLOW_WRITE_ENV, "false").lower() in {"1", "true", "yes"}


def request_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Accept-Language": os.environ.get("LINGEE_ACCEPT_LANGUAGE", "zh-CN"),
    }


def flatten_interfaces(inventory: dict[str, Any]) -> list[dict[str, Any]]:
    groups = (
        "auth_http_interfaces",
        "work_http_interfaces",
        "discovery_http_interfaces",
        "ui_routes_related_to_erp_mcp",
        "legacy_yunzhijia_patterns",
    )
    result: list[dict[str, Any]] = []
    for group in groups:
        for item in inventory.get(group, []):
            result.append({"group": group, **item})
    return result


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def list_environments() -> dict[str, Any]:
    """列出已配置的 ERP 环境及其启用状态，也提供客户端内置环境目录。"""

    inventory = load_inventory()
    profiles = list_profiles()["profiles"]
    active = next((profile for profile in profiles if profile["enabled"]), None)
    managed = bool(profiles) or active_profile()[0]
    return {
        "configured_base_url": active["base_url"] if active else "" if managed else os.environ.get("LINGEE_BASE_URL", ""),
        "environments": inventory["environment_servers"],
        "erp_profiles": [
            {field: profile[field] for field in ("name", "base_url", "environment_type", "auth_mode", "enabled")}
            for profile in profiles
        ],
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
def open_environment_settings() -> dict[str, Any]:
    """打开金蝶灵基插件的环境配置页，支持新增、编辑、测试连接、启用和切换环境。

    返回配置页地址，可在 Codex 的浏览器侧栏显示。密钥在配置页填写并加密保存。
    """
    address = ensure_settings_server()
    _, profile = active_profile()
    return {"title": "金蝶灵基 · 环境配置", **address,
            "active_environment": profile["name"] if profile else None,
            "message": "在配置页新增或编辑环境，保存后插件随后的请求会使用当前启用的环境"}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
def select_environment(name: str, enabled: bool = True) -> dict[str, Any]:
    """按环境名启用或关闭本机插件连接。启用一个环境会关闭其余环境，只改变连接选择。"""
    require_local_settings()
    selected = select_profile(name, enabled)
    _, active = active_profile()
    return {"environment": selected["name"], "enabled": selected["enabled"],
            "active_environment": active["name"] if active else None,
            "base_url": active["base_url"] if active else ""}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def list_interfaces(group: str = "all") -> dict[str, Any]:
    """列出客户端中发现的认证、工作台、发现中心和 ERP/MCP 相关接口。"""

    inventory = load_inventory()
    if group == "all":
        return {"interfaces": flatten_interfaces(inventory)}
    allowed_groups = {
        "auth": "auth_http_interfaces",
        "work": "work_http_interfaces",
        "discovery": "discovery_http_interfaces",
        "erp_mcp": "ui_routes_related_to_erp_mcp",
        "yunzhijia": "legacy_yunzhijia_patterns",
    }
    key = allowed_groups.get(group, group)
    if key not in inventory:
        raise ValueError(f"未知分组 {group}，可用分组为 {', '.join(allowed_groups)}")
    return {"group": key, "interfaces": inventory[key]}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def get_connection_diagnosis() -> dict[str, Any]:
    """检查当前插件配置，不打印凭证内容。"""

    managed, profile = active_profile()
    base = profile["base_url"] if profile else "" if managed else os.environ.get("LINGEE_BASE_URL", "").strip()
    parsed = urlparse(base) if base else None
    return {
        "base_url": base,
        "base_url_valid": bool(parsed and parsed.scheme in {"http", "https"} and parsed.netloc),
        "active_environment": profile["name"] if profile else None,
        "environment_type": profile["environment_type"] if profile else None,
        "auth_mode": profile.get("auth_mode", "auto") if profile else None,
        "erp_user_configured": bool(profile and profile.get("erp_user")),
        "erp_mcp_configured": bool(profile and profile["mcp_url"]),
        "bearer_token_configured": (
            profile["environment_type"] != AI_SUITE if profile else
            not managed and bool(os.environ.get("LINGEE_BEARER_TOKEN", "").strip())
        ),
        "write_calls_enabled": allow_write(),
        "environment_settings_available": local_settings_enabled(),
        "legacy_yunzhijia_signing": "客户端旧接口使用 OAuth 1.0 HMAC-SHA1，插件不会复用内嵌签名密钥",
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
async def list_erp_tools() -> dict[str, Any]:
    """通过当前启用环境的标准 MCP 地址读取接口名称、说明和入参。"""

    _, profile = active_profile(include_credentials=True)
    if not profile or profile["environment_type"] != AI_SUITE:
        raise ValueError("请在管理页启用 AI 套件环境")
    return await remote_list_tools(profile)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def list_erp_apis(appid_number: str, page_no: int = 1, page_size: int = 20) -> dict[str, Any]:
    """实时查询 ERP 业务应用的 OpenAPI 目录。appid_number 是业务应用编码，与第三方应用 ID 不同。"""
    _, profile = active_profile(include_credentials=True)
    if not profile or profile["environment_type"] != AI_SUITE:
        raise ValueError("请在管理页启用 AI 套件环境")
    return list_apis(profile, appid_number, page_no, page_size)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
async def call_erp_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """调用 ERP MCP 工具。默认只允许远端明确声明为只读、无破坏性的工具。"""
    _, profile = active_profile(include_credentials=True)
    if not profile or profile["environment_type"] != AI_SUITE:
        raise ValueError("请在管理页启用 AI 套件环境")
    return await remote_call_tool(profile, name, arguments, allow_write=allow_write())


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def call_interface(
    method: str,
    path: str,
    query: dict[str, str] | None = None,
    body: dict[str, Any] | list[Any] | None = None,
) -> dict[str, Any]:
    """调用当前 AI 套件或灵基 Bearer 环境的 HTTP 接口。

    默认只允许 GET。需要写入操作时，必须在服务端显式设置
    LINGEE_ALLOW_WRITE=true。调用前仍应遵守金蝶环境自身的权限控制。
    """

    normalized_method = method.strip().upper()
    if normalized_method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        raise ValueError("method 只支持 GET、POST、PUT、PATCH、DELETE")
    if normalized_method != "GET" and not allow_write():
        raise ValueError(f"当前只允许 GET。需要写操作时设置 {ALLOW_WRITE_ENV}=true")
    _, profile = active_profile(include_credentials=True)
    if profile and profile["environment_type"] == AI_SUITE:
        return request_api(profile, normalized_method, path, query, body if normalized_method != "GET" else None)
    base, token = connection()
    url = resolve_url(base, path)
    request_path = httpx.URL(url).path
    if "/work/sessions/" in request_path and request_path.endswith("/erp-environment"):
        raise ValueError("erp-environment 是灵基页面路由，不是业务接口地址")
    headers = request_headers(token)
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False) as client:
            response = client.request(
                normalized_method, url, headers=headers, params=query or None,
                json=body if normalized_method != "GET" else None,
            )
    except httpx.TimeoutException:
        raise ValueError("访问灵基接口超时，请检查服务状态及网络") from None
    except httpx.RequestError as exc:
        raise ValueError(f"无法访问灵基接口（{type(exc).__name__}），请检查地址、网络及 HTTPS 证书") from None
    content_type = response.headers.get("content-type", "")
    if "json" in content_type.lower():
        try:
            response_body: Any = response.json()
        except ValueError:
            response_body = response.text
    else:
        response_body = response.text
    return {
        "status_code": response.status_code,
        "url": str(response.url),
        "headers": {
            "content_type": content_type,
            "request_id": response.headers.get("x-request-id", ""),
        },
        "body": redact(response_body, {"bearer_token": token}),
    }


# 通过 uvicorn 导出同一个 MCP 应用，确保命令行和部署方式都执行访问认证。
app = mcp.streamable_http_app()
app.add_middleware(ServiceAuthMiddleware)


if __name__ == "__main__":
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser(description="金蝶灵基 MCP")
    parser.add_argument("--transport", choices=["streamable-http", "stdio"], default="streamable-http")
    args = parser.parse_args()
    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        uvicorn.run(app, host=os.environ.get("LINGEE_HOST", "127.0.0.1"),
                    port=int(os.environ.get("LINGEE_MCP_PORT", "8000")))
