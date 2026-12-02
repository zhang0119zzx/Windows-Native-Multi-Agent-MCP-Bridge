#Requires -Version 5.1
<#
.SYNOPSIS
  Register (or remove) the AgentBridge MCP server in a supervisor agent's MCP configuration.
.DESCRIPTION
  Never overwrites other MCP servers. Every file it edits is backed up first as
  <file>.agentbridge-backup-<timestamp>. An existing "agent-bridge" entry is left alone unless -Force.

    codex        uses `codex mcp add/remove` (writes ~/.codex/config.toml)
    kiro         edits ~/.kiro/settings/mcp.json (-Scope user) or <Workspace>\.kiro\settings\mcp.json
    antigravity  edits ~/.gemini/antigravity/mcp_config.json (override with -ConfigPath)

  The registered command is:
    <repo>\.venv\Scripts\python.exe -m agent_bridge.server --supervisor <id> --config <cfg> --data-dir <dir>
.EXAMPLE
  scripts\register-mcp.ps1 -Client codex
  scripts\register-mcp.ps1 -Client kiro -Scope workspace -Workspace D:\Projects\demo
  scripts\register-mcp.ps1 -Client antigravity -Uninstall
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true)][ValidateSet('codex', 'kiro', 'antigravity')][string]$Client,
    [string]$Supervisor,
    [ValidatePattern('^[A-Za-z0-9_-]{1,64}$')][string]$ServerName = 'agent-bridge',
    [ValidateSet('user', 'workspace')][string]$Scope = 'user',
    [string]$Workspace,
    [string]$ConfigPath,
    [string]$CodexExecutable,
    [string]$DataDir = (Join-Path $env:LOCALAPPDATA 'AgentBridge'),
    [string]$BridgeConfig,
    [switch]$Uninstall,
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root '.venv\Scripts\python.exe'
if (-not $Supervisor) { $Supervisor = $Client }
if ($Supervisor -notmatch '^[a-z0-9][a-z0-9_-]{0,31}$') { throw "invalid supervisor id '$Supervisor'" }
if (-not $BridgeConfig) { $BridgeConfig = Join-Path $DataDir 'agents.toml' }
if (-not $Uninstall -and -not (Test-Path $Py)) { throw '.venv missing; run scripts\install.ps1 first' }

$ServerArgs = @('-m', 'agent_bridge.server', '--supervisor', $Supervisor, '--data-dir', $DataDir)
if (Test-Path $BridgeConfig) { $ServerArgs += @('--config', $BridgeConfig) }
# Read-only tools that a supervisor may call without confirmation. Dispatch/cancel/cleanup still ask.
$AutoApprove = @('list_agents', 'health_check', 'list_tasks', 'get_task_status', 'get_task_result', 'get_task_logs', 'wait_tasks', 'get_task_diff')

function Backup-File([string]$path) {
    if (Test-Path $path) {
        $bak = "$path.agentbridge-backup-$(Get-Date -Format yyyyMMddHHmmssfff)"
        Copy-Item $path $bak
        Write-Host "backup: $bak"
    }
}

function Write-Utf8NoBom([string]$path, [string]$text) {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path) | Out-Null
    [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding $false))
}

function Update-JsonConfig([string]$path, [bool]$withAutoApprove) {
    $doc = $null
    if ((Test-Path $path) -and ((Get-Item $path).Length -gt 0)) {
        $text = [System.IO.File]::ReadAllText($path)
        if ($text.Trim()) { $doc = $text | ConvertFrom-Json }
    }
    if ($null -eq $doc) { $doc = [pscustomobject]@{} }
    if (-not ($doc.PSObject.Properties.Name -contains 'mcpServers')) {
        $doc | Add-Member -NotePropertyName mcpServers -NotePropertyValue ([pscustomobject]@{})
    }
    $servers = $doc.mcpServers
    $exists = $servers.PSObject.Properties.Name -contains $ServerName
    if ($Uninstall) {
        if (-not $exists) { Write-Host "'$ServerName' not present in $path; nothing to do"; return }
        if ($PSCmdlet.ShouldProcess($path, "remove MCP server '$ServerName'")) {
            Backup-File $path
            $servers.PSObject.Properties.Remove($ServerName)
            Write-Utf8NoBom $path ($doc | ConvertTo-Json -Depth 32)
            Write-Host "removed '$ServerName' from $path"
        }
        return
    }
    if ($exists -and -not $Force) { Write-Host "'$ServerName' already registered in $path (use -Force to replace)"; return }
    $entry = [ordered]@{ command = $Py; args = $ServerArgs; env = [pscustomobject]@{}; disabled = $false }
    if ($withAutoApprove) { $entry['autoApprove'] = $AutoApprove }
    if ($PSCmdlet.ShouldProcess($path, "register MCP server '$ServerName'")) {
        Backup-File $path
        if ($exists) { $servers.PSObject.Properties.Remove($ServerName) }
        $servers | Add-Member -NotePropertyName $ServerName -NotePropertyValue ([pscustomobject]$entry)
        Write-Utf8NoBom $path ($doc | ConvertTo-Json -Depth 32)
        Write-Host "registered '$ServerName' in $path"
    }
}

function Resolve-Codex {
    if ($CodexExecutable) { return $CodexExecutable }
    $bundled = Get-ChildItem (Join-Path $env:LOCALAPPDATA 'OpenAI\Codex\bin\*\codex.exe') -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($bundled) { return $bundled.FullName }
    $cmd = Get-Command codex -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw 'codex CLI not found; pass -CodexExecutable'
}

switch ($Client) {
    'codex' {
        $codex = Resolve-Codex
        $codexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
        $cfgFile = Join-Path $codexHome 'config.toml'
        & $codex mcp get $ServerName *> $null
        $exists = ($LASTEXITCODE -eq 0)
        if ($Uninstall) {
            if (-not $exists) { Write-Host "'$ServerName' not registered in Codex"; break }
            if ($PSCmdlet.ShouldProcess($cfgFile, "codex mcp remove $ServerName")) {
                Backup-File $cfgFile
                & $codex mcp remove $ServerName
                if ($LASTEXITCODE -ne 0) { throw 'codex mcp remove failed' }
            }
            break
        }
        if ($exists -and -not $Force) { Write-Host "'$ServerName' already registered in Codex (use -Force to replace)"; break }
        if ($PSCmdlet.ShouldProcess($cfgFile, "codex mcp add $ServerName")) {
            Backup-File $cfgFile
            if ($exists) { & $codex mcp remove $ServerName | Out-Null }
            & $codex mcp add $ServerName -- $Py @ServerArgs
            if ($LASTEXITCODE -ne 0) { throw 'codex mcp add failed' }
            Write-Host "registered '$ServerName' in Codex ($cfgFile)."
            Write-Host "Tip: Codex's default MCP tool timeout is 60s; keep wait_tasks timeout_seconds below it,"
            Write-Host "     or add 'tool_timeout_sec = 300' under [mcp_servers.$ServerName] in $cfgFile."
        }
    }
    'kiro' {
        if ($Scope -eq 'workspace') {
            if (-not $Workspace) { throw '-Workspace is required with -Scope workspace' }
            $path = Join-Path $Workspace '.kiro\settings\mcp.json'
        } else {
            $path = Join-Path $HOME '.kiro\settings\mcp.json'
            if (-not $Uninstall) {
                Write-Host 'note: the user-level Kiro mcp.json is also read by kiro-cli workers; AgentBridge blocks'
                Write-Host '      their dispatch attempts (job-object recursion guard), but -Scope workspace avoids exposing it at all.'
            }
        }
        Update-JsonConfig $path $true
    }
    'antigravity' {
        $path = if ($ConfigPath) { $ConfigPath } else { Join-Path $HOME '.gemini\antigravity\mcp_config.json' }
        Update-JsonConfig $path $false
    }
}
