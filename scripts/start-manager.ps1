#Requires -Version 5.1
<#
.SYNOPSIS
  Start AgentBridge Manager (local web UI) and open it in the default browser.
.DESCRIPTION
  Listens on 127.0.0.1 only (default port 8765, or [manager].port in agents.toml).
  If a Manager is already running on that port, the browser is pointed at it instead.
  Closing this window stops the Manager; MCP servers and running tasks are not affected.
.EXAMPLE
  scripts\start-manager.ps1
  scripts\start-manager.ps1 -Port 8800 -NoBrowser
#>
param(
    [ValidateRange(1024, 65535)][int]$Port,
    [string]$Config,
    [string]$DataDir,
    [switch]$NoBrowser
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Py)) { throw '.venv missing; run scripts\install.ps1 first' }
$argv = @('-m', 'agent_bridge.manager')
if ($Port) { $argv += @('--port', "$Port") }
if ($Config) { $argv += @('--config', $Config) }
if ($DataDir) { $argv += @('--data-dir', $DataDir) }
if ($NoBrowser) { $argv += '--no-browser' }
$host.UI.RawUI.WindowTitle = 'AgentBridge Manager'
& $Py @argv
exit $LASTEXITCODE
