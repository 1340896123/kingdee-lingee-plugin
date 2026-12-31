# 金蝶灵基 Codex 插件

在 Codex 中管理金蝶 ERP 连接，通过 MCP 查询 OpenAPI，并支持普通 Token 和增强 Token 认证。

## 功能

- 新增、编辑、测试和切换 ERP 环境。
- 自动识别、普通 Token、增强 Token 三种认证方式。
- 增强认证用户名与普通认证的手机号或邮箱分开填写。
- 缓存用户访问令牌，只读查询遇到 401 时刷新并重试一次。
- 提供标准 MCP 工具和 GPT Action HTTP 服务。
- 提供 app-build 的配置与认证适配，可导入本机已有的金蝶技能资料。

Windows 凭证使用当前用户的 DPAPI 加密。管理页只在本机监听，环境列表不返回密钥。默认允许查询，需要写入时由使用者调整服务配置。

## 安装

需要 Windows、PowerShell 7、Python 3.11 或更新版本，以及已安装的 Codex CLI。

```pwsh
git clone https://github.com/1340896123/kingdee-lingee-plugin.git
cd kingdee-lingee-plugin
pwsh -File .\setup.ps1
pwsh -File .\register-marketplace.ps1
```

`setup.ps1` 创建 Python 虚拟环境、安装依赖，并生成插件的本机启动配置。`register-marketplace.ps1` 在备份 Codex 配置后注册本地插件市场。

在 Codex 的插件页面刷新来源，选择“金蝶灵基插件”，安装“金蝶灵基”，然后新建聊天。

也可以直接运行环境管理页：

```pwsh
pwsh -File .\start.ps1 manage
```

打开 `http://127.0.0.1:18786`，填写自己的环境地址、数据中心、第三方应用 ID、密钥和网关标识。仓库不提供预置账号或连接凭证。

## 增强 Token 认证

在环境编辑页选择“增强 Token”，填写 ERP 登录用户名。如果普通认证使用手机号，可将登录用户名另填在“增强认证用户名”中。

“自动识别”先使用普通认证。只有 ERP 明确提示第三方应用已启用增强 Token 时，才调用 `/kapi/oauth2/getToken`。随机数 `nonce` 和时间 `timestamp` 每次自动生成，无需手动填写。

更多说明见 [认证与配置](docs/authentication.md)。

## app-build 适配

仓库提供运行入口、技能入口和配置适配代码。原始 app-build 脚本、SDK 资料和示例由使用者从有权使用的本机安装或资料包中导入：

```pwsh
pwsh -File .\scripts\import-app-build.ps1 -SourceDirectory 'D:\your-skills\app-build'
```

导入后可在 Codex 中选择“苍穹应用开发”，或运行：

```pwsh
.\.venv\Scripts\python.exe .\plugins\kingdee-lingee\scripts\app_build_runtime.py check
```

导入文件保留在本机，Git 默认忽略该目录。

## 上传到个人 ChatGPT 账号

生成轻量的私有上传包：

```pwsh
.\.venv\Scripts\python.exe .\scripts\build-cloud-package.py
```

ZIP 默认保存在 `.local/dist/kingdee-lingee-cloud.zip`，包含环境配置、增强 Token 认证、OpenAPI 查询和 app-build 运行入口。完整 app-build 资料库在本机导入；包含全部资料的版本已在上传时遇到服务器限制。

包内提供 `scripts/import-app-build.ps1`。安装到桌面客户端后，使用该脚本导入自己的 app-build 源目录。

在 ChatGPT 插件页面打开自己的插件，选择“编辑”，再从更多操作中选择“上传新版本”。更新已有插件时，用 `--plugin-name` 指定原插件标识，默认是 `lingee-chatgpt`。

上传包使用标准插件清单和 `uv` 启动本机 MCP。账号保存插件版本，安装包在支持本机 MCP 的桌面客户端中运行；浏览器不会直接执行电脑上的服务。环境凭证保存在运行插件的电脑，更新包不包含已保存的环境或密钥。

## Secure MCP Tunnel 与内网浏览器

在能够通过 NetBird 访问金蝶环境的常驻主机上运行 `tunnel_stdio.py`，
由 OpenAI 官方 tunnel-client 将标准 MCP 工具提供给 ChatGPT 网页端。
专用入口不公开本机配置编辑功能；可选的 Chromium 模块支持打开页面、读取控件、
截图、点击、填写、选择、键盘和 iframe 操作。浏览器交互默认关闭，必须由部署方明确启用。

完整部署、认证、安全设置及测试方法请参阅 [内网 Secure MCP Tunnel 与浏览器操作](docs/secure-mcp-tunnel.md)。

## 测试

```pwsh
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

核心检查覆盖认证缓存、自动识别、增强请求参数、错误信息、有效期、配置迁移、凭证保护和 MCP 调用。app-build 适配检查需要先导入原始技能，未导入时自动跳过。

`tests/verify_live.py` 用于配置好本机服务后的真实环境检查，只执行认证和目录查询。它读取本机已保存的环境，不包含测试账号。测试报告默认留在本机。

## 目录

```text
.agents/plugins/          Codex 插件市场清单
plugins/kingdee-lingee/   插件清单、技能入口与 app-build 适配
web/                     环境配置页面
tests/                   回归和真实环境检查
docs/                    使用说明
setup.ps1                安装依赖并生成本机启动配置
register-marketplace.ps1 注册本地插件市场
run.py                   管理页、MCP 与 Action 启动入口
```

此项目是第三方接入插件。
