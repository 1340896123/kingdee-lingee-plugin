param(
    [Parameter(Mandatory = $true)]
    [string]$SourceDirectory
)
$ErrorActionPreference = 'Stop'
$sourceRoot = (Resolve-Path -LiteralPath $SourceDirectory).Path
$projectRoot = Split-Path -Parent $PSScriptRoot
$targetRoot = Join-Path $projectRoot 'plugins\kingdee-lingee\vendor\kd-builtin-skills\app-build'

# 只接受完整 app-build 目录，避免把其他资料复制到插件入口。
foreach ($requiredFile in @('SKILL.md', 'scripts\kd_auth.py', 'skills\cosmic-meta-api\scripts\cosmic_api.py', 'skills\mcp-server\scripts\mcp_cli.py')) {
    if (-not (Test-Path -LiteralPath (Join-Path $sourceRoot $requiredFile) -PathType Leaf)) {
        throw "源目录缺少 $requiredFile，请选择完整的 app-build 目录。"
    }
}
if (Test-Path -LiteralPath $targetRoot) {
    throw '目标目录已经存在，本次没有覆盖。请先确认已导入的版本。'
}
New-Item -ItemType Directory -Path $targetRoot -Force | Out-Null
Get-ChildItem -LiteralPath $sourceRoot -Force | Copy-Item -Destination $targetRoot -Recurse
Write-Host '已导入 app-build。文件保存在 Git 忽略的本机目录，可运行 app_build_runtime.py check 检查路径。'
