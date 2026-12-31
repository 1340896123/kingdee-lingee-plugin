param(
    [string]$PythonExecutable = '',
    [switch]$SkipDependencyInstall
)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot

if ($PythonExecutable) {
    $pluginPython = (Resolve-Path -LiteralPath $PythonExecutable).Path
} else {
    $pluginPython = Join-Path $projectRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $pluginPython)) {
        python -m venv (Join-Path $projectRoot '.venv')
        if ($LASTEXITCODE -ne 0) { throw '创建 Python 环境失败，请安装 Python 3.11 或更新版本。' }
    }
}

if (-not $SkipDependencyInstall) {
    & $pluginPython -m pip install -r (Join-Path $projectRoot 'requirements.lock.txt')
    if ($LASTEXITCODE -ne 0) { throw '安装依赖失败，请检查上方的具体错误和网络连接。' }
}

# 启动配置只记录本机路径；ERP 账号和密钥由环境配置页保存。
$server = @{
    command = $pluginPython.Replace('\', '/')
    args = @('-u', (Join-Path $projectRoot 'run.py').Replace('\', '/'), 'mcp', '--transport', 'stdio')
    cwd = $projectRoot.Replace('\', '/')
    env = @{
        LINGEE_CONFIG_DB = (Join-Path $projectRoot '.local\environments.sqlite3').Replace('\', '/')
        LINGEE_ALLOW_WRITE = 'false'
    }
    startup_timeout_sec = 30
    tool_timeout_sec = 60
}
$mcpFile = Join-Path $projectRoot 'plugins\kingdee-lingee\.mcp.json'
@{mcpServers = @{lingee = $server}} | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $mcpFile -Encoding utf8NoBOM
Write-Host 'Python 启动配置已生成。运行 register-marketplace.ps1 注册插件来源，或运行 start.ps1 manage 打开环境配置。'
