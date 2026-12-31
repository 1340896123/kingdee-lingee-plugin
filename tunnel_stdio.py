"""Secure MCP Tunnel 专用 stdio 入口，不开放本机环境管理功能。"""

import asyncio
import os

# 必须在导入 server 前设置；不能继承本机桌面插件允许修改环境的配置。
os.environ["LINGEE_LOCAL_SETTINGS"] = "false"

from server import mcp


async def main() -> None:
    # 未启用的工具不参与远端 tools/list，而不是仅在调用时返回错误。
    for name in ("open_environment_settings", "select_environment"):
        mcp.remove_tool(name)
    session = None
    if os.environ.get("LINGEE_BROWSER_ENABLED", "false").lower() in {"true", "1", "yes"}:
        from browser_session import register_browser_tools
        session = register_browser_tools(mcp)
    try:
        await mcp.run_stdio_async()
    finally:
        if session:
            await session.close()


if __name__ == "__main__":
    asyncio.run(main())
