param(
    [string]$AdapterDirectory = $PSScriptRoot
)
$ErrorActionPreference = 'Stop'
$adapterRoot = (Resolve-Path -LiteralPath $AdapterDirectory).Path
$adapterPython = Join-Path $adapterRoot '.venv\Scripts\python.exe'
$adapterEntry = Join-Path $adapterRoot 'run.py'
if (-not (Test-Path -LiteralPath $adapterPython) -or -not (Test-Path -LiteralPath $adapterEntry)) {
    throw '没有找到 Python 环境或 run.py，请先运行 setup.ps1 安装依赖。'
}
if (-not (Test-Path -LiteralPath (Join-Path $adapterRoot 'environment_settings.py'))) {
    throw '接入服务版本过旧，请先使用 1.2 或更新版本的接入包。'
}
if (-not (Get-Command codex -ErrorAction SilentlyContinue)) {
    throw '没有找到 codex 命令，请在已安装 Codex CLI 的终端执行此脚本。'
}

# 插件通过 stdio 启动现有接入服务；配置文件只保存路径，不写入 ERP 密钥。
$server = @{
    command = $adapterPython.Replace('\', '/')
    args = @('-u', $adapterEntry.Replace('\', '/'), 'mcp', '--transport', 'stdio')
    cwd = $adapterRoot.Replace('\', '/')
    env = @{
        LINGEE_CONFIG_DB = (Join-Path $adapterRoot '.local\environments.sqlite3').Replace('\', '/')
        LINGEE_ALLOW_WRITE = 'false'
    }
    startup_timeout_sec = 30
    tool_timeout_sec = 60
}
$mcpFile = Join-Path $PSScriptRoot 'plugins\kingdee-lingee\.mcp.json'
@{mcpServers = @{lingee = $server}} | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $mcpFile -Encoding utf8

# 注册市场前备份 Codex 配置；注册只增加一个本地插件来源。
$codexConfig = Join-Path $env:USERPROFILE '.codex\config.toml'
if (Test-Path -LiteralPath $codexConfig) {
    $backupDirectory = Join-Path $env:USERPROFILE '.codex\backups\config'
    New-Item -ItemType Directory -Path $backupDirectory -Force | Out-Null
    $backupFile = Join-Path $backupDirectory ('config.toml.' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '.lingee-marketplace.bak')
    Copy-Item -LiteralPath $codexConfig -Destination $backupFile
    Write-Host "已备份 Codex 配置：$backupFile"
}
codex plugin marketplace add $PSScriptRoot --json
if ($LASTEXITCODE -ne 0) { throw '注册失败，请检查上方 Codex 返回的具体原因。' }
Write-Host '已注册“金蝶灵基插件”。刷新插件页并选择此来源，找到“金蝶灵基”后点击加号安装。'
