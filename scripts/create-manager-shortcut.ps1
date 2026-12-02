#Requires -Version 5.1
<#
.SYNOPSIS
  Create a desktop shortcut "AgentBridge Manager" that starts the Manager with your real agents.toml.
.DESCRIPTION
  The shortcut runs scripts\start-manager.ps1 with absolute paths only (program, script, -Config), so it
  does not depend on any working directory. Double-click it to start the Manager and open the browser;
  close its console window to stop the Manager (MCP servers and running tasks are not affected).
  -Config defaults to the file the MCP servers use: $env:AGENT_BRIDGE_CONFIG, else
  %LOCALAPPDATA%\AgentBridge\agents.toml. Use -Remove to delete the shortcut.
.EXAMPLE
  scripts\create-manager-shortcut.ps1
  scripts\create-manager-shortcut.ps1 -Remove
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Config,
    [switch]$Remove
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Target = Join-Path ([Environment]::GetFolderPath('Desktop')) 'AgentBridge Manager.lnk'
if ($Remove) {
    if ((Test-Path $Target) -and $PSCmdlet.ShouldProcess($Target, 'remove shortcut')) { Remove-Item $Target; Write-Host "removed $Target" }
    return
}
if (-not $Config) {
    $Config = if ($env:AGENT_BRIDGE_CONFIG) { $env:AGENT_BRIDGE_CONFIG } else { Join-Path $env:LOCALAPPDATA 'AgentBridge\agents.toml' }
}
$Config = $PSCmdlet.GetUnresolvedProviderPathFromPSPath($Config)  # relative to the PowerShell location
if (-not (Test-Path $Config)) { Write-Warning "$Config does not exist yet; the Manager will create it on the first save" }
$script = Join-Path $Root 'scripts\start-manager.ps1'
if (-not (Test-Path (Join-Path $Root '.venv\Scripts\python.exe'))) { throw '.venv missing; run scripts\install.ps1 first' }
$shell = (Get-Command pwsh -ErrorAction SilentlyContinue).Source
if (-not $shell) { $shell = (Get-Command powershell).Source }
if ($PSCmdlet.ShouldProcess($Target, 'create shortcut')) {
    $wsh = New-Object -ComObject WScript.Shell
    $lnk = $wsh.CreateShortcut($Target)
    $lnk.TargetPath = $shell
    $lnk.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$script`" -Config `"$Config`""
    $lnk.WorkingDirectory = $Root
    $lnk.Description = 'AgentBridge Manager (http://127.0.0.1:8765)'
    $lnk.IconLocation = "$shell,0"
    $lnk.Save()
    Write-Host "created $Target"
    Write-Host "  program: $shell"
    Write-Host "  script:  $script"
    Write-Host "  config:  $Config"
}
