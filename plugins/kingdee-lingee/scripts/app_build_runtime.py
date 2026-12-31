"""用插件当前环境运行内置 app-build 的原版 Python 命令。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
APP_BUILD_ROOT = PLUGIN_ROOT / "vendor" / "kd-builtin-skills" / "app-build"
# 保留上游 CLI 文件与参数，兼容原版命令发现和执行绑定。
ENTRY_POINTS = {
    "api": "skills/cosmic-meta-api/scripts/cosmic_api.py",
    "mcp": "skills/mcp-server/scripts/mcp_cli.py",
}


def plugin_connection() -> dict:
    config = json.loads((PLUGIN_ROOT / ".mcp.json").read_text(encoding="utf-8-sig"))
    connection = config["mcpServers"]["lingee"]
    # 云端插件包使用标准 PLUGIN_ROOT 占位符，运行脚本时按实际安装目录解析。
    root = str(PLUGIN_ROOT)
    connection["cwd"] = connection.get("cwd", root).replace("${PLUGIN_ROOT}", root)
    connection["env"] = {key: value.replace("${PLUGIN_ROOT}", root)
                         for key, value in connection.get("env", {}).items()}
    if connection["command"] == "uv":
        # 当前脚本已经运行在 uv 创建的 Python 环境中，子脚本复用同一解释器。
        connection["command"] = sys.executable
    return connection


def execution_environment(connection: dict) -> dict[str, str]:
    env = {**os.environ, **connection.get("env", {})}
    # 显式指定的配置数据库优先，便于使用隔离的测试配置。
    if os.environ.get("LINGEE_CONFIG_DB"):
        env["LINGEE_CONFIG_DB"] = os.environ["LINGEE_CONFIG_DB"]
    # 只对本次命令及其子进程加载适配，不改动系统 Python 或灵基自身的配置。
    env["LINGEE_APP_BUILD_RUNTIME"] = "1"
    env["LINGEE_APP_BUILD_ADAPTER"] = connection["cwd"]
    env["LINGEE_APP_BUILD_SOURCE"] = str(APP_BUILD_ROOT)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    runtime_path = str(PLUGIN_ROOT / "runtime")
    env["PYTHONPATH"] = runtime_path + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def checked_script(relative_path: str) -> Path:
    target = (APP_BUILD_ROOT / relative_path).resolve()
    if not target.is_relative_to(APP_BUILD_ROOT.resolve()) or target.suffix != ".py" or not target.is_file():
        raise ValueError("请指定内置 app-build 目录下已存在的 Python 脚本")
    return target


def check(connection: dict) -> dict:
    sys.path.insert(0, connection["cwd"])
    env = execution_environment(connection)
    for key in ("LINGEE_CONFIG_DB", "LINGEE_ALLOW_WRITE"):
        if key in env:
            os.environ[key] = env[key]
    from environments import active_profile
    _, profile = active_profile()
    return {
        "skill": "app-build", "source_root": str(APP_BUILD_ROOT),
        "python": connection["command"], "source_available": (APP_BUILD_ROOT / "SKILL.md").is_file(),
        "active_environment": profile["name"] if profile else None,
        "environment_type": profile["environment_type"] if profile else None,
        "write_calls_enabled": os.environ.get("LINGEE_ALLOW_WRITE", "false").lower() in {"true", "1", "yes"},
        "entry_points": {name: str(checked_script(path)) for name, path in ENTRY_POINTS.items()},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="金蝶灵基内置 app-build 运行入口")
    parser.add_argument("action", choices=["check", "api", "mcp", "run"])
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        connection = plugin_connection()
        if args.action == "check":
            print(json.dumps(check(connection), ensure_ascii=False))
            return 0
        if args.action == "run" and not args.arguments:
            raise ValueError("run 命令需要指定一个相对 APP_BUILD_ROOT 的脚本路径")
        path = args.arguments[0] if args.action == "run" else ENTRY_POINTS[args.action]
        arguments = args.arguments[1:] if args.action == "run" else args.arguments
        target = checked_script(path)
        return subprocess.run([connection["command"], str(target), *arguments],
                              env=execution_environment(connection)).returncode
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"status": False, "message": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
