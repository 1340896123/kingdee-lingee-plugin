"""读取本机已保存的测试环境，验证真实服务；只调用目录查询，不写 ERP 数据。"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("LINGEE_CONFIG_DB", str(ROOT / ".local" / "environments.sqlite3"))

import anyio
import httpx
from mcp import ClientSession
from mcp import StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from environments import active_profile
from erp_mcp import list_tools
from run import plugin_token


async def main():
    token = os.environ.get("LINGEE_PLUGIN_TOKEN") or plugin_token()
    headers = {"Authorization": "Bearer " + token}
    evidence = {"time": datetime.now(timezone(timedelta(hours=8))).isoformat(), "checks": []}
    def record(name, ok, **details):
        evidence["checks"].append({"name": name, "ok": ok, **details})

    async with httpx.AsyncClient(timeout=55, trust_env=False) as client:
        public = (await client.get("http://127.0.0.1:18786/api/profiles")).json()["profiles"]
        profile = next(p for p in public if p["enabled"])
        form = {**profile, "environment_id": profile["id"]}
        result = await client.post("http://127.0.0.1:18786/api/probe", json=form)
        record("管理页真实鉴权及目录查询", result.status_code == 200 and result.json()["ok"], result=result.json())
        result = await client.get("http://127.0.0.1:18787/diagnosis")
        record("Action 拒绝未认证请求", result.status_code == 401, status=result.status_code)
        result = await client.get("http://127.0.0.1:18787/erp-apis", headers=headers,
                                  params={"appid_number": "open", "page_size": 2})
        data = result.json()
        record("Action 读取真实 ERP 目录", result.status_code == 200 and data.get("body", {}).get("status") is True,
               status=result.status_code, total=(data.get("body", {}).get("data") or {}).get("totalCount"))
        result = await client.post("http://127.0.0.1:18787/call", headers=headers,
                                   json={"method": "POST", "path": "/not-sent"})
        record("Action 默认拒绝写入", result.status_code == 422, status=result.status_code)
        result = await client.post("http://127.0.0.1:18000/mcp", json={})
        record("MCP 拒绝未认证请求", result.status_code == 401, status=result.status_code)

    async with httpx.AsyncClient(headers=headers, timeout=40, trust_env=False) as client:
        async with streamable_http_client("http://127.0.0.1:18000/mcp", http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                tools = await session.list_tools()
                required = {"list_environments", "list_interfaces", "get_connection_diagnosis", "list_erp_tools",
                            "list_erp_apis", "call_erp_tool", "call_interface"}
                record("标准 MCP 初始化及工具发现", required <= {tool.name for tool in tools.tools},
                       protocol=initialized.protocolVersion, tools=[tool.name for tool in tools.tools])
                result = await session.call_tool("list_erp_apis", {"appid_number": "open", "page_size": 2})
                data = result.structuredContent or {}
                record("MCP 调用真实 ERP 目录", not result.isError and data.get("body", {}).get("status") is True,
                       total=(data.get("body", {}).get("data") or {}).get("totalCount"))
                result = await session.call_tool("call_interface", {"method": "GET",
                    "path": "/kapi/v2/open/openapi_apilist/queryByApp",
                    "query": {"appid_number": "open", "pageNo": "1", "pageSize": "1"}})
                record("MCP 通用 HTTP 查询", not result.isError,
                       status=(result.structuredContent or {}).get("status_code"))
                result = await session.call_tool("call_interface", {"method": "POST", "path": "/not-sent"})
                record("MCP 默认拒绝写入", result.isError)

    parameters = StdioServerParameters(command=sys.executable,
        args=[str(ROOT / "run.py"), "mcp", "--transport", "stdio"], env=dict(os.environ))
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            record("标准 MCP stdio 工具发现", {"open_environment_settings", "select_environment"} <= {tool.name for tool in tools.tools})

    upstream = active_profile(include_credentials=True)[1]
    # 明确记录目标 ERP 的 MCP 是否可用，不与适配器自身的 MCP 结果混淆。
    upstream["mcp_url"] = upstream["base_url"].rstrip("/") + "/mcp/"
    try:
        result = await list_tools(upstream)
        evidence["upstream_erp_mcp"] = {"available": True, "tools": len(result["tools"])}
    except ValueError as exc:
        evidence["upstream_erp_mcp"] = {"available": False, "reason": str(exc)}
    evidence["passed"] = sum(check["ok"] for check in evidence["checks"])
    evidence["total"] = len(evidence["checks"])
    target = ROOT / "validation" / "live_results.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    if evidence["passed"] != evidence["total"]:
        raise SystemExit(1)


if __name__ == "__main__":
    anyio.run(main)
