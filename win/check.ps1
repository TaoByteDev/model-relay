<#
.SYNOPSIS
  一条命令验完：健康检查 -> 模型列表 -> 非流式 -> 流式。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\check.ps1 -Server 100.88.12.34 -Token 你的令牌
#>
param(
    [Parameter(Mandatory = $true)][string]$Server,
    [int]$Port = 8080,
    [Parameter(Mandatory = $true)][string]$Token,
    [string]$Model = ""
)

$base = "http://${Server}:$Port"
$h = @{ Authorization = "Bearer $Token"; "Content-Type" = "application/json" }
$fail = 0

function Step($name, $block) {
    Write-Host "`n[$name] " -NoNewline -ForegroundColor Cyan
    try { & $block } catch { Write-Host "失败：$($_.Exception.Message)" -ForegroundColor Red; $script:fail++ }
}

Step "1/4 健康检查" {
    $r = Invoke-RestMethod "$base/healthz" -TimeoutSec 8
    Write-Host "OK  上游=$($r.upstream)  版本=$($r.version)" -ForegroundColor Green
}

Step "2/4 模型列表" {
    $r = Invoke-RestMethod "$base/v1/models" -Headers $h -TimeoutSec 10
    $ids = $r.data | ForEach-Object { $_.id }
    Write-Host "OK  可用模型：$($ids -join ', ')" -ForegroundColor Green
    if (-not $Model) { $script:Model = $ids[0] }
    if (-not $Model) { throw "模型列表是空的" }
}

if ($Model) {
    Step "3/4 非流式对话（model=$Model）" {
        $body = @{ model = $Model; messages = @(@{ role = "user"; content = "用一句话介绍你自己" }) } |
                ConvertTo-Json -Depth 6
        $r = Invoke-RestMethod "$base/v1/chat/completions" -Method Post -Headers $h -Body $body -TimeoutSec 60
        Write-Host "OK  回复：$($r.choices[0].message.content)" -ForegroundColor Green
    }

    Step "4/4 流式对话（看是否逐字到）" {
        $body = @{ model = $Model; stream = $true; messages = @(@{ role = "user"; content = "数 1 到 10" }) } |
                ConvertTo-Json -Depth 6
        $sw = [Diagnostics.Stopwatch]::StartNew()
        $req = [Net.HttpWebRequest]::Create("$base/v1/chat/completions")
        $req.Method = "POST"; $req.ContentType = "application/json"
        $req.Headers.Add("Authorization", "Bearer $Token")
        $req.Timeout = 60000
        $bytes = [Text.Encoding]::UTF8.GetBytes($body)
        $req.ContentLength = $bytes.Length
        $s = $req.GetRequestStream(); $s.Write($bytes, 0, $bytes.Length); $s.Close()
        $resp = $req.GetResponse()
        $sr = New-Object IO.StreamReader($resp.GetResponseStream())
        $first = $null; $n = 0; $text = ""
        while (($line = $sr.ReadLine()) -ne $null) {
            if ($line.StartsWith("data:") -and $line -notmatch "\[DONE\]") {
                if ($null -eq $first) { $first = $sw.ElapsedMilliseconds }
                $n++
                try { $text += ($line.Substring(5) | ConvertFrom-Json).choices[0].delta.content } catch {}
            }
        }
        $sr.Close(); $resp.Close(); $sw.Stop()
        if ($null -eq $first) { throw "一个数据块都没收到" }
        Write-Host "OK  首块 ${first}ms，共 $n 块，总长 $($sw.ElapsedMilliseconds)ms" -ForegroundColor Green
        Write-Host "    内容：$text"
        if ($sw.ElapsedMilliseconds - $first -lt 50 -and $n -gt 3) {
            Write-Host "    注意：所有块几乎同时到，可能中间有代理在做缓冲。" -ForegroundColor Yellow
        }
    }
}

Write-Host ""
if ($fail -eq 0) { Write-Host "全部通过 ✅" -ForegroundColor Green; exit 0 }
else { Write-Host "$fail 项失败 ❌" -ForegroundColor Red; exit 1 }