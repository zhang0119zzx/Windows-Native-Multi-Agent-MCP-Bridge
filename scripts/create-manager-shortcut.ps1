#Requires -Version 5.1
<#
.SYNOPSIS
  Create a desktop shortcut "AgentBridge Manager" that runs scripts\start-manager.ps1.
.DESCRIPTION
  Double-click the shortcut to start the Manager and open the browser. The console window shows
  the address; close it to stop the Manager. Use -Remove to delete the shortcut.
.EXAMPLE
  scripts\create-manager-shortcut.ps1
  scripts\create-manager-shortcut.ps1 -Remove
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param([switch]$Remove)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Target = Join-Path ([Environment]::GetFolderPath('Desktop')) 'AgentBridge Manager.lnk'
if ($Remove) {
    if ((Test-Path $Target) -and $PSCmdlet.ShouldProcess($Target, 'remove shortcut')) { Remove-Item $Target; Write-Host "removed $Target" }
    return
}
$shell = (Get-Command pwsh -ErrorAction SilentlyContinue).Source
if (-not $shell) { $shell = (Get-Command powershell).Source }
$script = Join-Path $Root 'scripts\start-manager.ps1'
if ($PSCmdlet.ShouldProcess($Target, 'create shortcut')) {
    $wsh = New-Object -ComObject WScript.Shell
    $lnk = $wsh.CreateShortcut($Target)
    $lnk.TargetPath = $shell
    $lnk.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$script`""
    $lnk.WorkingDirectory = $Root
    $lnk.Description = 'AgentBridge Manager (http://127.0.0.1:8765)'
    $lnk.IconLocation = "$shell,0"
    $lnk.Save()
    Write-Host "created $Target"
}
