#Requires -Version 5.1
<#
.SYNOPSIS
  Capture screenshots of a running AgentBridge Manager with headless Microsoft Edge (for docs).
.DESCRIPTION
  Read-only: only GET requests are made. Uses a throw-away Edge profile under %TEMP%.
.EXAMPLE
  scripts\capture-manager-screenshots.ps1 -OutDir docs\screenshots -Pages @{ overview = '/'; agents = '/agents' }
#>
param(
    [string]$BaseUrl = 'http://127.0.0.1:8765',
    [Parameter(Mandatory = $true)][string]$OutDir,
    [Parameter(Mandatory = $true)][hashtable]$Pages,
    [int]$Width = 1440,
    [int]$Height = 1500
)
$ErrorActionPreference = 'Stop'
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $edge) { throw 'Microsoft Edge not found' }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$profile = Join-Path $env:TEMP "agentbridge-edge-shots"
foreach ($name in $Pages.Keys) {
    $file = Join-Path (Resolve-Path $OutDir) "$name.png"
    $url = $BaseUrl + $Pages[$name]
    & $edge --headless=new --disable-gpu --hide-scrollbars --no-first-run "--user-data-dir=$profile" `
        "--window-size=$Width,$Height" "--screenshot=$file" $url 2>$null | Out-Null
    Write-Host "$name -> $file"
}
