param(
    [Parameter(Position = 0, ValueFromRemainingArguments = $true)]
    [string[]]$Query,
    [int]$Limit = 8,
    [switch]$List
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

# Search-only helper bundled for cloudmusic-cli. It prints candidate lines
# ending in "id=<number>", which main.ps1 parses for "search" and
# "play <song name>". It does not play audio.

$keyword = ($Query -join ' ').Trim()
if (-not $keyword) {
    Write-Output 'usage: search-netease.ps1 <keyword> [-Limit n]'
    exit 1
}

$headers = @{
    'Referer' = 'https://music.163.com/'
    'User-Agent' = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}
$encoded = [uri]::EscapeDataString($keyword)
$url = "https://music.163.com/api/search/get/web?csrf_token=&s=$encoded&type=1&offset=0&total=true&limit=$Limit"

try {
    $response = Invoke-WebRequest -Uri $url -Headers $headers -UseBasicParsing -TimeoutSec 20
    $json = $response.Content | ConvertFrom-Json
} catch {
    Write-Output ("search failed: " + $_.Exception.Message)
    exit 1
}

$songs = @()
if ($json.result -and $json.result.songs) {
    $songs = @($json.result.songs)
}
if ($songs.Count -eq 0) {
    Write-Output ("no result for: " + $keyword)
    exit 2
}

$i = 0
foreach ($song in $songs) {
    $i++
    $artists = @($song.artists) | ForEach-Object { $_.name }
    $artistText = ($artists -join ' / ')
    if (-not $artistText) { $artistText = '?' }

    $durationMs = 0
    try { $durationMs = [long]$song.duration } catch { }
    $minutes = [math]::Floor($durationMs / 60000)
    $seconds = [math]::Floor(($durationMs % 60000) / 1000)
    $duration = '{0}:{1:00}' -f $minutes, $seconds
    Write-Output ('[{0}] {1}  -  {2}  ({3})  id={4}' -f $i, $song.name, $artistText, $duration, $song.id)
}
exit 0
