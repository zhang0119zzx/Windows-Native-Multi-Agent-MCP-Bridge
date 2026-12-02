#Requires -Version 5.1
<#
.SYNOPSIS
  Remove AgentBridge's machine-level footprint. Removes only things AgentBridge created.
.DESCRIPTION
  1. Refuses to continue while AgentBridge still has worktrees (clean them up or pass -Force).
  2. Removes the generated Kiro agent profiles ~/.kiro/agents/agentbridge-*.json.
  3. With -Workspace: removes the project-level registrations (Kiro, Codex, Antigravity) from those projects.
  4. With -UserLevel: removes user-level registrations (Codex `codex mcp remove`, ~/.kiro/settings/mcp.json,
     ~/.gemini/antigravity/mcp_config.json). Every edited file is backed up first by register-mcp.ps1.
  5. With -RemoveData: deletes the data directory (database, logs, agents.toml, worktrees folder).
  6. With -RemoveVenv: deletes the project's .venv.
  7. Removes the "AgentBridge Manager" desktop shortcut if scripts\create-manager-shortcut.ps1 created one.
  The source folder itself is left in place; delete it manually afterwards.
.EXAMPLE
  scripts\uninstall.ps1 -Workspace D:\Projects\demo -UserLevel -RemoveData -RemoveVenv -WhatIf
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string[]]$Workspace = @(),
    [switch]$UserLevel,
    [switch]$RemoveData,
    [switch]$RemoveVenv,
    [string]$DataDir = (Join-Path $env:LOCALAPPDATA 'AgentBridge'),
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Register = Join-Path $PSScriptRoot 'register-mcp.ps1'

$wtRoot = Join-Path $DataDir 'worktrees'
$left = @(Get-ChildItem $wtRoot -Directory -ErrorAction SilentlyContinue)
if ($left.Count -gt 0 -and -not $Force) {
    Write-Host "AgentBridge still owns $($left.Count) worktree(s) under $wtRoot." -ForegroundColor Yellow
    Write-Host 'Integrate or save the worker changes, then call cleanup_workspace for those tasks (or pass -Force).'
    exit 1
}

$kiroAgents = Join-Path $(if ($env:KIRO_HOME) { $env:KIRO_HOME } else { Join-Path $HOME '.kiro' }) 'agents'
foreach ($f in Get-ChildItem $kiroAgents -Filter 'agentbridge-*.json' -ErrorAction SilentlyContinue) {
    if ($PSCmdlet.ShouldProcess($f.FullName, 'remove generated Kiro agent profile')) { Remove-Item $f.FullName; Write-Host "removed $($f.FullName)" }
}

foreach ($ws in $Workspace) {
    foreach ($client in 'kiro', 'codex', 'antigravity') {
        & $Register -Client $client -Scope workspace -Workspace $ws -Uninstall -WhatIf:$WhatIfPreference
    }
}
if ($UserLevel) {
    & $Register -Client codex -Uninstall -WhatIf:$WhatIfPreference
    & $Register -Client kiro -Scope user -Uninstall -WhatIf:$WhatIfPreference
    & $Register -Client antigravity -Uninstall -WhatIf:$WhatIfPreference
}
if ($RemoveData -and (Test-Path $DataDir)) {
    if ($PSCmdlet.ShouldProcess($DataDir, 'delete AgentBridge data directory')) { Remove-Item $DataDir -Recurse -Force; Write-Host "removed $DataDir" }
}
$shortcut = Join-Path ([Environment]::GetFolderPath('Desktop')) 'AgentBridge Manager.lnk'
if (Test-Path $shortcut) {
    if ($PSCmdlet.ShouldProcess($shortcut, 'remove AgentBridge Manager desktop shortcut')) { Remove-Item $shortcut; Write-Host "removed $shortcut" }
}
$venv = Join-Path $Root '.venv'
if ($RemoveVenv -and (Test-Path $venv)) {
    if ($PSCmdlet.ShouldProcess($venv, 'delete virtual environment')) { Remove-Item $venv -Recurse -Force; Write-Host "removed $venv" }
}
Write-Host 'Done. Agent CLIs (codex, kiro-cli, agy) and their logins were not touched.'
