<#
.SYNOPSIS
  在 Windows 上配置中继网关的客户端环境变量。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\setup-client.ps1 -Server 100.88.12.34 -Token 你生成的48位令牌

  想临时只在本窗口生效就加 -Session
#>
param(
    [Parameter(Mandatory = $true)][string]$Server,
    [int]$Port = 8080,
    [Parameter(Mandatory = $true)][string]$Token,
    [switch]$Session
)

$base = "http://${Server}:$Port/v1"
$scope = if ($Session) { "Process" } else { "User" }

[Environment]::SetEnvironmentVariable("OPENAI_BASE_URL", $base, $scope)
[Environment]::SetEnvironmentVariable("OPENAI_API_KEY", $Token, $scope)
# 有些客户端读这两个名字
[Environment]::SetEnvironmentVariable("OPENAI_API_BASE", $base, $scope)

Write-Host ""
Write-Host "已写入 $scope 环境变量：" -ForegroundColor Green
Write-Host "  OPENAI_BASE_URL = $base"
Write-Host "  OPENAI_API_KEY  = $($Token.Substring(0,[Math]::Min(6,$Token.Length)))…(已隐藏)"
Write-Host ""
if (-not $Session) {
    Write-Host "新开的终端才会读到。当前窗口要立刻用，执行：" -ForegroundColor Yellow
    Write-Host "  `$env:OPENAI_BASE_URL='$base'; `$env:OPENAI_API_KEY='$Token'"
}
Write-Host ""
Write-Host "自检：powershell -ExecutionPolicy Bypass -File .\check.ps1 -Server $Server -Port $Port -Token $Token"
