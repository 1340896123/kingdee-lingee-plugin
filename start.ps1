param(
    [ValidateSet('manage', 'mcp', 'action', 'token')]
    [string]$Service = 'manage',
    [int]$Port = 0
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pluginPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pluginPython)) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw '创建 Python 环境失败，请安装 Python 3.11 或更新版本。' }
    & $pluginPython -m pip install -r requirements.lock.txt
    if ($LASTEXITCODE -ne 0) { throw '安装依赖失败，请检查网络和上方的具体错误。' }
}
$pluginArguments = @('run.py', $Service)
if ($Port -gt 0) { $pluginArguments += @('--port', $Port) }
& $pluginPython @pluginArguments
exit $LASTEXITCODE
