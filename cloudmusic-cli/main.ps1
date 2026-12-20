#Requires -Version 5.1

param(
    [Parameter(Position = 0, ValueFromRemainingArguments = $true)]
    [string[]]$ArgList = @()
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$script:AsTaskGeneric = $null
$script:Manager = $null
$script:SmtcReady = $false
$script:WheelScript = if ($env:CLOUDMUSIC_WHEEL) { $env:CLOUDMUSIC_WHEEL } else { Join-Path $PSScriptRoot 'play-netease.ps1' }

Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
public static class CloudMusicWindow {
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")]
    public static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);
    [DllImport("user32.dll")]
    public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetClassName(IntPtr hWnd, StringBuilder className, int maxCount);
    [DllImport("user32.dll")]
    public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);
    public static int MinimizeAll() {
        var pids = new HashSet<uint>();
        foreach (var p in Process.GetProcessesByName("cloudmusic")) { pids.Add((uint)p.Id); }
        int count = 0;
        EnumWindows(delegate(IntPtr h, IntPtr l) {
            uint pid;
            GetWindowThreadProcessId(h, out pid);
            var cls = new StringBuilder(256);
            GetClassName(h, cls, 256);
            if (pids.Contains(pid) && IsWindowVisible(h) && cls.ToString() != "DesktopLyrics") { ShowWindowAsync(h, 6); count++; }
            return true;
        }, IntPtr.Zero);
        return count;
    }
}
'@

function Initialize-Smtc {
    if ($script:SmtcReady) { return }
    if ($PSVersionTable.PSVersion.Major -ne 5) {
        throw 'SMTC 需要 Windows PowerShell 5.1，请通过随附的 cloudmusic.cmd 调用。'
    }
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $script:AsTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
            $_.Name -eq 'AsTask' -and
            $_.GetParameters().Count -eq 1 -and
            $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
        })[0]
    $null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
    $script:Manager = Await-WinRt (
        [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()
    ) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
    $script:SmtcReady = $true
}

function Await-WinRt {
    param(
        [Parameter(Mandatory = $true)]$Operation,
        [Parameter(Mandatory = $true)][Type]$ResultType
    )
    $asTask = $script:AsTaskGeneric.MakeGenericMethod($ResultType)
    $task = $asTask.Invoke($null, @($Operation))
    $task.Wait(-1) | Out-Null
    return $task.Result
}

function Get-CloudMusicSession {
    Initialize-Smtc
    foreach ($session in $script:Manager.GetSessions()) {
        if ($session.SourceAppUserModelId -match 'cloudmusic') { return $session }
    }
    return $null
}

function Get-CloudMusicStatus {
    $session = Get-CloudMusicSession
    if ($null -eq $session) {
        return [pscustomobject]@{
            ok      = $false
            session = $false
            message = '没有发现网易云桌面端的 Windows 媒体会话'
        }
    }
    $props = Await-WinRt ($session.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
    $info = $session.GetPlaybackInfo()
    $timeline = $session.GetTimelineProperties()
    $status = $info.PlaybackStatus.ToString()
    $position = $timeline.Position
    $hasTimeline = $timeline.EndTime.TotalSeconds -gt 0
    if ($hasTimeline -and $status -eq 'Playing') {
        try {
            $elapsed = [DateTimeOffset]::Now - [DateTimeOffset]$timeline.LastUpdatedTime
            if ($elapsed.TotalMilliseconds -gt 0) { $position = $position.Add($elapsed) }
            if ($position -gt $timeline.EndTime) { $position = $timeline.EndTime }
        } catch { }
    }
    [pscustomobject]@{
        ok           = $true
        app          = $session.SourceAppUserModelId
        title        = $props.Title
        artist       = $props.Artist
        album        = $props.AlbumTitle
        status       = $status
        timeline     = $hasTimeline
        positionSec  = if ($hasTimeline) { [Math]::Round($position.TotalSeconds, 1) } else { $null }
        durationSec  = if ($hasTimeline) { [Math]::Round($timeline.EndTime.TotalSeconds, 1) } else { $null }
    }
}

function Invoke-Transport {
    param([Parameter(Mandatory = $true)][string]$Operation)
    $session = Get-CloudMusicSession
    if ($null -eq $session) {
        throw '没有发现网易云桌面端的媒体会话。'
    }
    switch ($Operation) {
        'play'   { $op = $session.TryPlayAsync() }
        'pause'  { $op = $session.TryPauseAsync() }
        'toggle' { $op = $session.TryTogglePlayPauseAsync() }
        'next'   { $op = $session.TrySkipNextAsync() }
        'prev'   { $op = $session.TrySkipPreviousAsync() }
        default  { throw "未知的播放控制: $Operation" }
    }
    $accepted = [bool](Await-WinRt $op ([bool]))
    [pscustomobject]@{ ok = $accepted; action = $Operation } | ConvertTo-Json -Compress
    if (-not $accepted) { exit 1 }
}

function Send-Orpheus {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Payload)
    $json = $Payload | ConvertTo-Json -Compress
    $base64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($json))
    Start-Process -FilePath ("orpheus://" + $base64) | Out-Null
    Start-Sleep -Milliseconds 500
    for ($i = 0; $i -lt 4; $i++) {
        [CloudMusicWindow]::MinimizeAll() | Out-Null
        Start-Sleep -Milliseconds 250
    }
    [pscustomobject]@{ ok = $true; sent = $Payload } | ConvertTo-Json -Compress
}

function Assert-Digits {
    param([string]$Value, [string]$Name = 'ID')
    if ($Value -notmatch '^\d+$') { throw "$Name 必须是纯数字。" }
    return $Value
}

function Invoke-WheelSearch {
    param([string[]]$Terms)
    if ($Terms.Count -eq 0 -or ($Terms -join ' ').Trim().Length -eq 0) {
        throw '请给搜索词，例如: cloudmusic search 林俊杰 江南'
    }
    if (-not (Test-Path -LiteralPath $script:WheelScript)) {
        throw "找不到放歌轮的搜索脚本: $($script:WheelScript)"
    }
    & $script:WheelScript -Query $Terms -List
}

function Invoke-Main {
    $action = if ($ArgList.Count -gt 0) { $ArgList[0].ToLowerInvariant() } else { 'status' }
    $rest = @(if ($ArgList.Count -gt 1) { $ArgList[1..($ArgList.Count - 1)] })

    switch ($action) {
        'help' { Show-Usage; return }
        '-h'   { Show-Usage; return }
        '--help' { Show-Usage; return }
        'status' { Get-CloudMusicStatus | ConvertTo-Json -Depth 4; return }
        'start' {
            $exe = if ($env:CLOUDMUSIC_EXE) { $env:CLOUDMUSIC_EXE } else { 'C:\Program Files\NetEase\CloudMusic\cloudmusic.exe' }
            if (-not (Test-Path -LiteralPath $exe)) { throw "找不到客户端: $exe（可用环境变量 CLOUDMUSIC_EXE 指定路径）" }
            if (-not (Get-Process -Name cloudmusic -ErrorAction SilentlyContinue)) {
                Start-Process -FilePath $exe
                Write-Output '{"ok":true,"started":true}'
            } else {
                Write-Output '{"ok":true,"started":false,"message":"客户端已在运行"}'
            }
            return
        }
        'play' {
            $arg = ($rest -join ' ').Trim()
            if (-not $arg) { throw '用法: cloudmusic play <歌曲ID|歌名>' }
            if ($arg -match '^\d+$') {
                Send-Orpheus ([ordered]@{ type = 'song'; id = $arg; cmd = 'play' })
            } else {
                if (-not (Test-Path -LiteralPath $script:WheelScript)) {
                    throw "找不到放歌轮的搜索脚本: $($script:WheelScript)"
                }
                $hits = @(& $script:WheelScript -Query $rest -List 6>&1 | ForEach-Object { "$_" })
                $hits | ForEach-Object { Write-Output $_ }
                $hit = $hits | Where-Object { $_ -match ' id=(\d+)\s*$' } | Select-Object -First 1
                if (-not $hit -or -not ($hit -match ' id=(\d+)\s*$')) {
                    throw "放歌轮子搜到了列表，但没取到歌曲ID。"
                }
                Send-Orpheus ([ordered]@{ type = 'song'; id = $Matches[1]; cmd = 'play' })
            }
            return
        }
        'search' {
            Invoke-WheelSearch -Terms $rest
            return
        }
        'playlist' {
            $id = Assert-Digits -Value $rest[0] -Name '歌单ID'
            Send-Orpheus ([ordered]@{ type = 'playlist'; id = $id; cmd = 'play' })
            return
        }
        'album' {
            $id = Assert-Digits -Value $rest[0] -Name '专辑ID'
            Send-Orpheus ([ordered]@{ type = 'album'; id = $id; cmd = 'play' })
            return
        }
        'pause'  { Invoke-Transport -Operation 'pause'; return }
        'resume' { Invoke-Transport -Operation 'play'; return }
        'toggle' { Invoke-Transport -Operation 'toggle'; return }
        'next'   { Invoke-Transport -Operation 'next'; return }
        'prev'   { Invoke-Transport -Operation 'prev'; return }
        'seek' {
            if ($rest[0] -notmatch '^[+-]?\d+(\.\d+)?$') { throw '秒数格式示例: 30、+10、-10' }
            $value = if ($rest[0] -match '^[+-]') { $rest[0] } else { [double]$rest[0] }
            Send-Orpheus ([ordered]@{ cmd = 'seek'; value = $value })
            return
        }
        'volume' {
            if ($rest[0] -notmatch '^\d+(\.\d+)?$' -or [double]$rest[0] -gt 100) { throw '音量应为 0-100 的数字。' }
            Send-Orpheus ([ordered]@{ cmd = 'volume'; value = [double]$rest[0] })
            return
        }
        'mode' {
            if ($rest[0] -notin @('cycle', 'single', 'random', 'order')) { throw 'mode 可选: cycle、single、random、order' }
            Send-Orpheus ([ordered]@{ cmd = 'mode'; value = $rest[0] })
            return
        }
        'addnext' {
            if ($rest.Count -eq 0) { throw '至少提供一个歌曲ID。' }
            $ids = @($rest | ForEach-Object { Assert-Digits -Value $_ -Name '歌曲ID' })
            Send-Orpheus ([ordered]@{ cmd = 'playingList'; type = 'addToNext'; value = $ids })
            return
        }
        'clear' {
            Send-Orpheus ([ordered]@{ cmd = 'playingList'; type = 'clear' })
            return
        }
        default { throw "未知命令: $action`n`n$(Show-Usage)" }
    }
}

function Show-Usage {
@'
  cloudmusic status                     播放状态
  cloudmusic start                      启动
  cloudmusic search <关键词>            用我们的放歌轮子搜歌（列出编号和歌曲ID）
  cloudmusic play <歌曲ID|歌名>         用桌面端播放：数字ID，或按歌名搜第一条
  cloudmusic playlist <歌单ID>          用桌面端播放歌单
  cloudmusic album <专辑ID>             用桌面端播放专辑
  cloudmusic pause | resume | toggle    暂停 / 继续 / 切换播放暂停
  cloudmusic next | prev                下一首 / 上一首
  cloudmusic seek <秒>                  跳到指定秒数
  cloudmusic volume <0-100>             设置桌面端音量
  cloudmusic mode cycle|single|random|order
                                        列表循环 / 单曲循环 / 随机 / 顺序播放
  cloudmusic addnext <歌曲ID> [歌曲ID...]
                                        把歌曲添加到“下一首播放”
  cloudmusic clear                      清空当前播放队列
  cloudmusic help                       显示本帮助
'@ | Write-Output
}

try {
    Invoke-Main
} catch {
    [pscustomobject]@{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
    exit 1
}
