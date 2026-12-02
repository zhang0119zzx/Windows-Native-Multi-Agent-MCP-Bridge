#Requires -Version 5.1
<#
.SYNOPSIS
  Install AgentBridge for the current user (Windows native, no admin rights needed).
.DESCRIPTION
  1. Checks Python 3.12+ and git.
  2. Ensures uv is available (installs it with pip only when -InstallUv is given).
  3. Creates .venv with `uv sync`.
  4. Creates the data directory and copies configs\agents.example.toml to <DataDir>\agents.toml
     if no config exists yet (an existing config is never overwritten).
  5. Runs the doctor report.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -InstallUv
#>
[CmdletBinding()]
param(
    [switch]$InstallUv,
    [string]$DataDir = (Join-Path $env:LOCALAPPDATA 'AgentBridge')
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot

function Fail([string]$msg) { Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }

Write-Host '== AgentBridge install ==' -ForegroundColor Cyan
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { Fail 'python not found on PATH (install Python 3.12+ from python.org)' }
$ver = & python -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$ver -lt [version]'3.12') { Fail "Python 3.12+ required, found $ver" }
Write-Host "python $ver OK"

if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Fail 'git not found on PATH (install Git for Windows)' }
Write-Host (git --version)

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    if ($InstallUv) {
        Write-Host 'installing uv with pip --user ...'
        & python -m pip install --user --disable-pip-version-check -q uv
        $userScripts = & python -c "import sysconfig; print(sysconfig.get_path('scripts', 'nt_user'))"
        $env:PATH = "$userScripts;$env:PATH"
    }
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Fail 'uv not found. Re-run with -InstallUv, or install it from https://docs.astral.sh/uv/'
    }
}
Write-Host (uv --version)

Push-Location $Root
try {
    & uv sync
    if ($LASTEXITCODE -ne 0) { Fail 'uv sync failed' }
} finally { Pop-Location }

New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
$cfg = Join-Path $DataDir 'agents.toml'
if (Test-Path $cfg) {
    Write-Host "config exists, left unchanged: $cfg"
} else {
    Copy-Item (Join-Path $Root 'configs\agents.example.toml') $cfg
    Write-Host "created config: $cfg (edit executables / limits there)"
}

Write-Host ''
& (Join-Path $PSScriptRoot 'doctor.ps1') -Config $cfg -DataDir $DataDir
Write-Host ''
Write-Host 'Next: register the MCP server with your supervisor agent, for example:' -ForegroundColor Cyan
Write-Host '  powershell -ExecutionPolicy Bypass -File scripts\register-mcp.ps1 -Client codex'
