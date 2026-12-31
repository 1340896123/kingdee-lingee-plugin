"""启动本机管理页、MCP 或 Action，三个服务共用当前目录的加密配置。"""

import argparse
import os
import secrets
import sys
from pathlib import Path

import uvicorn

from environments import _credentials

# 默认端口避开原接入包可能正在使用的 8786 和 8000。
SERVICE_PORTS = {"manage": 18786, "mcp": 18000, "action": 18787}
ROOT = Path(__file__).resolve().parent


def plugin_token() -> str:
    directory = ROOT / ".local"
    directory.mkdir(exist_ok=True, mode=0o700)
    file = directory / "plugin-token.dpapi"
    if not file.exists():
        token = secrets.token_urlsafe(32)
        # Windows 使用 DPAPI；其他系统需要设置 LINGEE_CONFIG_KEY。
        payload = _credentials({"plugin_token": token})
        try:
            with file.open("xb") as stream:
                stream.write(payload)
        except FileExistsError:
            pass
    return _credentials(file.read_bytes())["plugin_token"]


def main():
    parser = argparse.ArgumentParser(description="金蝶灵基接入服务")
    parser.add_argument("service", choices=[*SERVICE_PORTS, "token"])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    parser.add_argument("--transport", choices=["streamable-http", "stdio"], default="streamable-http")
    # 独立配置页从命令行接收数据库和日志路径，不依赖 MCP 进程的环境变量。
    parser.add_argument("--config-db")
    parser.add_argument("--log-file")
    args = parser.parse_args()
    if args.log_file:
        Path(args.log_file).parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(args.log_file, "a", encoding="utf-8", buffering=1)
    if args.config_db:
        os.environ["LINGEE_CONFIG_DB"] = args.config_db
    os.environ.setdefault("LINGEE_CONFIG_DB", str(ROOT / ".local" / "environments.sqlite3"))
    if args.service == "token":
        print(os.environ.get("LINGEE_PLUGIN_TOKEN") or plugin_token())
        return
    if args.service == "manage" and args.host not in {"127.0.0.1", "localhost"}:
        parser.error("环境管理页只能在本机监听，请使用 127.0.0.1")
    if args.service == "mcp" and args.transport == "stdio":
        # 本机 stdio 插件可以打开管理页和切换环境；公开 HTTP 服务不提供此权限。
        os.environ["LINGEE_LOCAL_SETTINGS"] = "true"
        from server import mcp
        mcp.run(transport="stdio")
        return
    if args.service != "manage":
        os.environ.setdefault("LINGEE_PLUGIN_TOKEN", plugin_token())
    module = {"manage": "manage_server", "mcp": "server", "action": "action_server"}[args.service]
    uvicorn.run(module + ":app", host=args.host, port=args.port or SERVICE_PORTS[args.service],
                proxy_headers=False, log_level="warning")


if __name__ == "__main__":
    main()
