---
name: app-build
description: 使用本机导入的金蝶苍穹 app-build 技能查找或开发表单、字段、规则、Java 与 KingScript 插件，查询或发布 OpenAPI，以及管理 MCP 服务。
---

# 苍穹应用开发

先确认已使用仓库中的 `scripts/import-app-build.ps1` 导入有权使用的 app-build 目录。未导入时，提示用户提供本机源目录；环境配置功能可以独立使用。

先读取[原始技能入口](../../vendor/kd-builtin-skills/app-build/SKILL.md)，再按其中的路由读取当前任务需要的材料。原始包根目录为插件根目录下的 `vendor/kd-builtin-skills/app-build`，将它作为 `APP_BUILD_ROOT`。原文的相对路径均从该目录或相应原文所在目录解析。

## Codex 中的运行方式

连接信息使用插件“环境配置”里当前启用的 AI 套件环境。原脚本通过适配入口运行，配置与认证在内存中传递，原始脚本和灵基自身配置保持原样。

用插件 `.mcp.json` 中 `mcpServers.lingee.command` 指定的 Python 执行插件根目录下的 `scripts/app_build_runtime.py`。先运行 `check` 查看路径和当前环境，不返回凭证。

```text
{python} {PLUGIN_ROOT}/scripts/app_build_runtime.py check
{python} {PLUGIN_ROOT}/scripts/app_build_runtime.py api --stdout <原始 cosmic_api 子命令及参数>
{python} {PLUGIN_ROOT}/scripts/app_build_runtime.py mcp --stdout list --page-size 20
{python} {PLUGIN_ROOT}/scripts/app_build_runtime.py run <相对 APP_BUILD_ROOT 的 Python 脚本路径> <参数>
```

`api` 指向原始 `skills/cosmic-meta-api/scripts/cosmic_api.py`，`mcp` 指向原始 `skills/mcp-server/scripts/mcp_cli.py`，原有参数和执行结果保留。子进程会继承同一份环境适配。

平台写入仍取决于插件的 `LINGEE_ALLOW_WRITE` 设置；默认只读。需要新增或修改在线对象时，遵守用户指定的目标和上游命令的验证要求。不要用本地 DYM 重建代替未提供的在线接口。

原文提到的 `present_artifacts` 等灵基专有工具不由本插件提供。当前宿主没有该工具时，用 Codex 可用的文件展示方式交付产物，并明确没有执行的宿主动作。
