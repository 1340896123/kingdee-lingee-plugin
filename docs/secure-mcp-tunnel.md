# 内网 Secure MCP Tunnel 与浏览器操作

本项目已经有独立的 FastMCP Server，不需要另外搭建一套 ERP 接口服务。
专用入口 `tunnel_stdio.py` 通过标准 stdio MCP 复用现有认证、OpenAPI、
ERP MCP 调用和加密环境配置，同时从远端工具列表移除本机环境编辑与切换功能。
可选浏览器模块通过内网主机上的真实 Chromium 打开金蝶环境。

## 使用场景

ChatGPT → OpenAI Secure MCP Tunnel → 内网主机上的 tunnel-client →
`tunnel_stdio.py` → 当前启用的金蝶环境（通过 NetBird 或本地网络）。

浏览器也运行在同一内网主机，不对外开放浏览器、金蝶服务或管理页端口。
OpenAI 官方说明：
https://developers.openai.com/api/docs/guides/secure-mcp-tunnels

## 1. 内网主机与环境配置

在已加入 NetBird、能够访问金蝶环境的常驻 Linux VM 上部署本项目，
使用普通用户运行服务。建议 MCP 服务与浏览器使用独立服务账号。
Windows 同样可以运行 Python 入口；环境凭证使用当前用户 DPAPI，
Linux 使用管理员提供的 Fernet 密钥，不能直接迁移 Windows 的 DPAPI 密文。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
```

只使用 ERP API 时安装 `requirements.txt`，不需要浏览器依赖。

使用固定配置目录并限制权限。首次安装生成一次 Fernet 密钥，后续复用，
绝不能每次启动生成新密钥，否则已存储的 ERP 凭证将无法解密。

```bash
install -d -m 700 "$HOME/.config/LingeeChatGPTPlugin"
umask 077
CONFIG_DIR="$HOME/.config/LingeeChatGPTPlugin"
if [ ! -f "$CONFIG_DIR/config.key" ]; then
  .venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())' > "$CONFIG_DIR/config.key"
fi
export LINGEE_CONFIG_KEY="$(cat "$CONFIG_DIR/config.key")"
export LINGEE_CONFIG_DB="$CONFIG_DIR/environments.sqlite3"
.venv/bin/python run.py manage --config-db "$LINGEE_CONFIG_DB"
```

管理页仅监听本机端口 18786。通过内网主机本地浏览器或经授权的 SSH 本地端口转发，
录入实际金蝶 ERP 地址、数据中心、第三方应用、密钥、用户账号，选择认证方式，
测试并启用环境。不要将密钥发送给 ChatGPT 或保存在 Git。

## 2. 配置浏览器

仅启用浏览与截图：

```bash
export LINGEE_BROWSER_ENABLED=true
export LINGEE_ALLOW_WRITE=false
export LINGEE_BROWSER_ALLOW_INTERACTION=false
```

默认浏览器使用当前启用环境的地址。若 API 与 Web 入口路径不同，部署方可设置
`LINGEE_BROWSER_START_URL` 为真实界面地址。默认只允许当前环境的 HTTP/HTTPS
来源；若金蝶登录经过其他可信 SSO 来源，由管理员在
`LINGEE_BROWSER_ALLOWED_ORIGINS` 中逗号分隔列明，不接受通配符。

浏览器登录资料保存在配置数据库同一目录下的 `browser-profiles/`，
按当前环境及来源隔离。该目录必须保持私有，不对外提供下载。

在第一次登录或会话过期时，先停止使用同一个浏览器资料目录的隧道进程，
在具有图形界面的内网主机、本地显示会话或经授权的内网远程桌面中执行：

```bash
.venv/bin/python browser_session.py
```

完成真实金蝶登录后按 Enter，关闭浏览器并保留会话。
密码、验证码不通过 MCP 输入；不要将账号密码传递到聊天中。
如果服务端需要无头运行，可在完成登录后再次启动隧道。

只有明确批准由 AI 进行界面交互时，部署方才设置：

```bash
export LINGEE_ALLOW_WRITE=true
export LINGEE_BROWSER_ALLOW_INTERACTION=true
```

点击、输入、选择和按键可能触发业务写入，因此必须同时打开两个设置。
ERP 本身的用户权限仍有效；不应将管理控制台或高权限账号用于日常查询。

## 3. 建立官方安全隧道

在 https://platform.openai.com/settings/organization/tunnels 创建私有 Tunnel，
将其关联到使用金蝶插件的 ChatGPT 工作区和 Platform 组织。
创建需 Tunnels Read + Manage，运行客户端需 Tunnels Read + Use。
从 https://github.com/openai/tunnel-client/releases/latest 安装官方客户端。

由安全的环境变量/服务配置注入运行时 API Key `CONTROL_PLANE_API_KEY`，
以及实际 `LINGEE_TUNNEL_ID`，不要输出密钥。tunnel-client 与 MCP 子进程在
同一个有 NetBird 路由的主机上运行，且需允许出站 HTTPS 到 OpenAI。

以下假定项目安装路径不含空格，当前 shell 保持前述 ERP 配置及 browser 环境变量：

```bash
tunnel-client init --sample sample_mcp_stdio_local \
  --profile lingee \
  --tunnel-id "$LINGEE_TUNNEL_ID" \
  --mcp-command "$PWD/.venv/bin/python $PWD/tunnel_stdio.py"
tunnel-client doctor --profile lingee --explain
tunnel-client run --profile lingee
```

运行时只需本机 stdio，不需要开放 MCP HTTP 端口。
同一服务账号、同一配置目录及同一密钥需持久化，建议通过 systemd 等常驻服务运行。

ChatGPT 网页端的插件设置中选择“添加自定义 MCP 服务”，连接类型选择 Tunnel，
选择上述已验证的 Tunnel ID，配置并安装私有插件。现有桌面插件的 stdio 配置仍保留；
未建立实际 Tunnel 前，不应将现有插件切换为未经验证的远程地址。

## 4. 工具及实际验收

- 原有环境诊断、OpenAPI 目录和 ERP MCP 调用继续可用。
- `browser_open` 打开授权金蝶页面。
- `browser_snapshot` 读取页面可访问性结构和 iframe 索引。
- `browser_screenshot` 返回真实 PNG。
- `browser_click`、`browser_fill`、`browser_select`、`browser_press` 操作可见控件。
- `browser_scroll` 滚动视口；`browser_close` 关闭浏览器并保留登录资料。

先从 ChatGPT 发起诊断、只读 OpenAPI 查询和 `browser_open`、截图，
通过后再启用需要的业务交互。MCP 工具不执行任意 JavaScript、任意本机文件读取、
任意 URL 导航；未批准的网页来源及本机环境管理操作不对远端开放。
如界面需要额外认证来源，请由部署方按实际环境配置，禁止批量放行其他内网系统。

自动化测试使用真实 MCP 客户端、Chromium 和独立本地 HTTP 测试页，
不代替真实金蝶环境的联调验收：

```bash
.venv/bin/python -m unittest discover -s tests -p test_tunnel_browser.py -v
```

浏览器测试需要安装可用 Chromium，也可以通过 `LINGEE_BROWSER_EXECUTABLE`
指定由管理员安装的真实 Chromium 可执行文件。
