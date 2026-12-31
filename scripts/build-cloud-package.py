"""构建可上传至个人 ChatGPT 账号的 ZIP，不加入本机环境和凭证。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "kingdee-lingee"
# 只打包明确列出的服务源码；数据库、缓存和真实环境报告不属于发布内容。
SERVICE_FILES = (
    "action_server.py", "api_inventory.json", "browser_session.py", "cloud_stdio.py", "environment_settings.py",
    "environments.py", "erp_client.py", "erp_mcp.py", "manage_server.py", "openapi.yaml",
    "requirements.txt", "requirements.lock.txt", "requirements-browser.txt", "run.py", "server.py", "service_auth.py", "tunnel_stdio.py",
)
IGNORED_PARTS = {".git", ".local", ".venv", ".temp", "__pycache__", ".pytest_cache", ".kd"}


def source_files(directory: Path):
    for file in sorted(directory.rglob("*")):
        relative = file.relative_to(directory)
        if not file.is_file() or any(part in IGNORED_PARTS for part in relative.parts):
            continue
        if file.name.startswith(".env") or file.suffix in {".pyc", ".pyo", ".sqlite3", ".db", ".dpapi", ".log"}:
            continue
        yield file


def build(output: Path, plugin_name: str, include_app_build: bool) -> dict:
    manifest = json.loads((PLUGIN / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    # 更新已有账号插件时保留其原来的名称，显示名称继续使用“金蝶灵基”。
    manifest["name"] = plugin_name
    manifest["repository"] = "https://github.com/1340896123/kingdee-lingee-plugin"
    manifest["interface"]["defaultPrompt"] = "打开环境配置，查看当前环境或测试增强 Token 认证。"
    manifest["interface"]["longDescription"] = (
        "在支持本机 MCP 的桌面客户端中管理金蝶 ERP 环境，支持普通 Token、增强 Token 和自动识别认证。"
        "可查询 OpenAPI，并使用 app-build 进行苍穹开发。连接凭证加密保存在运行插件的电脑。"
    )
    portable = {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name": plugin_name, "version": manifest["version"],
        "description": manifest["description"], "author": manifest["author"],
        "keywords": manifest["keywords"],
        "repository": manifest["repository"],
        "extensions": {"com.openai": {"interface": manifest["interface"]}},
    }
    server = {
        "type": "stdio", "command": "uv",
        "args": ["run", "--no-project", "--with-requirements", "${PLUGIN_ROOT}/requirements.txt",
                 "python", "${PLUGIN_ROOT}/cloud_stdio.py"],
        "cwd": "${PLUGIN_ROOT}", "env": {"LINGEE_ALLOW_WRITE": "false"},
    }
    entries: dict[str, bytes] = {}
    for name in SERVICE_FILES:
        entries[name] = (ROOT / name).read_bytes()
    entries["docs/secure-mcp-tunnel.md"] = (ROOT / "docs/secure-mcp-tunnel.md").read_bytes()
    for directory in ("web",):
        for file in source_files(ROOT / directory):
            entries[file.relative_to(ROOT).as_posix()] = file.read_bytes()
    for directory in ("assets", "skills", "runtime", "scripts"):
        for file in source_files(PLUGIN / directory):
            entries[file.relative_to(PLUGIN).as_posix()] = file.read_bytes()
    # 轻量上传包也提供资料导入命令，目标目录按单个插件包的布局调整。
    importer = (ROOT / "scripts" / "import-app-build.ps1").read_text(encoding="utf-8")
    entries["scripts/import-app-build.ps1"] = importer.replace(
        "plugins\\kingdee-lingee\\vendor\\", "vendor\\"
    ).encode("utf-8")
    if include_app_build:
        builtin = PLUGIN / "vendor" / "kd-builtin-skills" / "app-build"
        if not (builtin / "SKILL.md").is_file():
            raise ValueError("没有找到 app-build，请先导入本机有权使用的原始技能资料")
        for file in source_files(builtin):
            entries[file.relative_to(PLUGIN).as_posix()] = file.read_bytes()
        skill_path = "skills/app-build/SKILL.md"
        skill = entries[skill_path].decode("utf-8")
        skill = skill.replace(
            "先确认已使用仓库中的 `scripts/import-app-build.ps1` 导入有权使用的 app-build 目录。未导入时，提示用户提供本机源目录；环境配置功能可以独立使用。",
            "本私有插件包已包含本机使用的完整 app-build 脚本、子技能和资料。",
        )
        entries[skill_path] = skill.encode("utf-8")
    # uv 会先准备依赖环境，随后再运行原版命令适配入口。
    skill_path = "skills/app-build/SKILL.md"
    skill = entries[skill_path].decode("utf-8").replace(
        "用插件 `.mcp.json` 中 `mcpServers.lingee.command` 指定的 Python 执行插件根目录下的 `scripts/app_build_runtime.py`。",
        "使用 `uv run --no-project --with-requirements {PLUGIN_ROOT}/requirements.txt python` 运行插件根目录下的 `scripts/app_build_runtime.py`。",
    ).replace("{python} {PLUGIN_ROOT}/scripts/", "uv run --no-project --with-requirements {PLUGIN_ROOT}/requirements.txt python {PLUGIN_ROOT}/scripts/")
    entries[skill_path] = skill.encode("utf-8")
    documents = {
        "plugin.json": portable,
        ".codex-plugin/plugin.json": manifest,
        "mcp.json": {"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json", "mcpServers": {"lingee": server}},
        ".mcp.json": {"mcpServers": {"lingee": server}},
    }
    for name, data in documents.items():
        entries[name] = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for name, contents in sorted(entries.items()):
            archive.writestr(name, contents)
    return {"path": str(output), "version": manifest["version"], "files": len(entries),
            "bytes": output.stat().st_size, "includes_app_build": include_app_build}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成个人 ChatGPT 插件上传包")
    parser.add_argument("--output", type=Path, default=ROOT / ".local" / "dist" / "kingdee-lingee-cloud.zip")
    parser.add_argument("--plugin-name", default="lingee-chatgpt")
    parser.add_argument("--include-app-build", action="store_true")
    args = parser.parse_args()
    print(json.dumps(build(args.output.resolve(), args.plugin_name, args.include_app_build), ensure_ascii=False))
