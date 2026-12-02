#Requires -Version 5.1
<#
.SYNOPSIS
  Register (or remove) the AgentBridge MCP server in a supervisor agent's MCP configuration.
.DESCRIPTION
  Never overwrites other MCP servers. Every file it edits is backed up first as
  <file>.agentbridge-backup-<timestamp>. An existing "agent-bridge" entry is left alone unless -Force.

    codex        -Scope workspace: edits <Workspace>\.codex\config.toml (project scope, trusted projects only)
                 -Scope user: uses `codex mcp add/remove` (writes ~/.codex/config.toml)
    kiro         edits ~/.kiro/settings/mcp.json (-Scope user) or <Workspace>\.kiro\settings\mcp.json
    antigravity  -Scope workspace: edits <Workspace>\.agents\mcp_config.json (agy CLI, App, IDE)
                 -Scope user: edits ~/.gemini/config/mcp_config.json (global file of agy CLI, App and IDE; the older
                 ~/.gemini/antigravity/mcp_config.json is a link to it after Antigravity's migration);
                 -ConfigPath for any other file. Symbolic links are written through, never replaced.

  -ByRepository (user scope): the server gets --project-from-repository instead of --project, so ONE user-level
  entry serves every project: each task's repository selects the project, and repositories that are not a
  configured project of this supervisor are refused.

  The registered command is:
    <repo>\.venv\Scripts\python.exe -m agent_bridge.server --supervisor <id> [--project <pid>] --data-dir <dir> --config <cfg>

  -Project <pid> names a [projects.<pid>] table in agents.toml: that MCP server then only dispatches to the
  project's workers and uses its default permission profile. AgentBridge Manager always passes it.
.EXAMPLE
  scripts\register-mcp.ps1 -Client codex
  scripts\register-mcp.ps1 -Client kiro -Scope workspace -Workspace D:\Projects\demo
  scripts\register-mcp.ps1 -Client kiro -Scope workspace -Workspace D:\Projects\demo -Project demo -Force
  scripts\register-mcp.ps1 -Client antigravity -Uninstall
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true)][ValidateSet('codex', 'kiro', 'antigravity')][string]$Client,
    [string]$Supervisor,
    [ValidatePattern('^[a-z0-9][a-z0-9_-]{0,63}$')][string]$Project,
    [switch]$ByRepository,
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

if ($Project -and $ByRepository) { throw '-Project and -ByRepository are mutually exclusive' }
$ServerArgs = @('-m', 'agent_bridge.server', '--supervisor', $Supervisor)
if ($Project) { $ServerArgs += @('--project', $Project) }
if ($ByRepository) { $ServerArgs += '--project-from-repository' }
$ServerArgs += @('--data-dir', $DataDir)
if (Test-Path $BridgeConfig) { $ServerArgs += @('--config', $BridgeConfig) }
# Read-only tools that a supervisor may call without confirmation. Dispatch/cancel/cleanup still ask.
$AutoApprove = @('list_agents', 'health_check', 'list_tasks', 'get_task_status', 'get_task_result', 'get_task_logs', 'wait_tasks', 'get_task_diff')

function Backup-File([string]$path) {
    $path = Resolve-LinkTarget $path
    if (Test-Path $path) {
        $bak = "$path.agentbridge-backup-$(Get-Date -Format yyyyMMddHHmmssfff)"
        Copy-Item $path $bak
        Write-Host "backup: $bak"
    }
}

function Resolve-LinkTarget([string]$path) {
    # Write THROUGH symbolic links (e.g. ~/.gemini/antigravity/mcp_config.json -> ~/.gemini/config/mcp_config.json)
    # so the atomic move never replaces the link itself.
    for ($i = 0; $i -lt 8; $i++) {
        $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
        # Only symbolic links are followed; a hard link is the file itself and is edited in place.
        if (-not $item -or $item.LinkType -ne 'SymbolicLink') { return $path }
        $target = @($item.Target)[0]
        if (-not [System.IO.Path]::IsPathRooted($target)) { $target = Join-Path (Split-Path -Parent $path) $target }
        $path = $target
    }
    throw "too many symbolic links: $path"
}

function Write-Utf8NoBom([string]$path, [string]$text) {
    # Atomic: write a temp file next to the target, then move it over the target.
    $path = Resolve-LinkTarget $path
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path) | Out-Null
    $tmp = "$path.agentbridge-tmp-$PID"
    [System.IO.File]::WriteAllText($tmp, $text, (New-Object System.Text.UTF8Encoding $false))
    Move-Item -LiteralPath $tmp -Destination $path -Force
}

function Read-JsonDocument([string]$text) {
    # PowerShell 7.5+ converts date-like strings to DateTime unless told not to; keep other servers' values verbatim.
    $cmd = Get-Command ConvertFrom-Json
    if ($cmd.Parameters.ContainsKey('DateKind')) { return ($text | ConvertFrom-Json -DateKind String) }
    return ($text | ConvertFrom-Json)
}

function Update-JsonConfig([string]$path, [bool]$withAutoApprove) {
    # A symbolic link reports Length 0; read (and later write) its target so other servers are not lost.
    $path = Resolve-LinkTarget $path
    $doc = $null
    if ((Test-Path $path) -and ((Get-Item $path).Length -gt 0)) {
        $text = [System.IO.File]::ReadAllText($path)
        if ($text.Trim()) { $doc = Read-JsonDocument $text }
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
    if ($Client -eq 'antigravity') { $entry['timeoutSeconds'] = 600 }  # default per-tool-call limit is 180 s
    if ($PSCmdlet.ShouldProcess($path, "register MCP server '$ServerName'")) {
        Backup-File $path
        if ($exists) { $servers.PSObject.Properties.Remove($ServerName) }
        $servers | Add-Member -NotePropertyName $ServerName -NotePropertyValue ([pscustomobject]$entry)
        Write-Utf8NoBom $path ($doc | ConvertTo-Json -Depth 32)
        Write-Host "registered '$ServerName' in $path"
    }
}

function ConvertTo-TomlString([string]$s) { '"' + ($s -replace '\\', '\\' -replace '"', '\"') + '"' }

function Update-CodexProjectToml([string]$path) {
    # Edits only the [mcp_servers.<ServerName>] table (and its sub-tables); everything else is kept verbatim.
    $path = Resolve-LinkTarget $path
    $text = if (Test-Path $path) { [System.IO.File]::ReadAllText($path) } else { '' }
    $nameRe = [regex]::Escape($ServerName)
    $ownHeader = "^\s*\[\s*mcp_servers\.(?:$nameRe|`"$nameRe`")(?:\.[^\]]*)?\s*\]"
    # Line-based removal: drop our table headers and every line up to the next foreign table header.
    $kept = New-Object System.Collections.Generic.List[string]
    $skipping = $false; $exists = $false
    foreach ($line in ($text -split "\r?\n")) {
        if ($line -match $ownHeader) { $skipping = $true; $exists = $true; continue }
        if ($skipping -and $line -match '^\s*\[') { $skipping = $false }
        if (-not $skipping) { $kept.Add($line) }
    }
    $base = ($kept -join "`n").TrimEnd()
    if ($Uninstall) {
        if (-not $exists) { Write-Host "'$ServerName' not present in $path; nothing to do"; return }
        if ($PSCmdlet.ShouldProcess($path, "remove MCP server '$ServerName'")) {
            Backup-File $path
            Write-Utf8NoBom $path ($base + "`n")
            Write-Host "removed '$ServerName' from $path"
        }
        return
    }
    if ($exists -and -not $Force) { Write-Host "'$ServerName' already registered in $path (use -Force to replace)"; return }
    $argList = ($ServerArgs | ForEach-Object { ConvertTo-TomlString $_ }) -join ', '
    $lines = @(
        "[mcp_servers.$ServerName]",
        "command = $(ConvertTo-TomlString $Py)",
        "args = [$argList]",
        'startup_timeout_sec = 30',
        'tool_timeout_sec = 300'
    )
    foreach ($tool in $AutoApprove) { $lines += @('', "[mcp_servers.$ServerName.tools.$tool]", 'approval_mode = "approve"') }
    if ($PSCmdlet.ShouldProcess($path, "register MCP server '$ServerName'")) {
        Backup-File $path
        if (-not $exists) { $base = $text.TrimEnd() }
        $new = ($(if ($base) { "$base`n`n" } else { '' })) + ($lines -join "`n") + "`n"
        Write-Utf8NoBom $path $new
        Write-Host "registered '$ServerName' in $path"
        Write-Host "note: Codex loads project .codex/config.toml only for trusted projects (trust the folder once in Codex)."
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
        if ($Scope -eq 'workspace') {
            if (-not $Workspace) { throw '-Workspace is required with -Scope workspace' }
            Update-CodexProjectToml (Join-Path $Workspace '.codex\config.toml')
            break
        }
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
        if ($ConfigPath) { $path = $ConfigPath }
        elseif ($Scope -eq 'workspace') {
            if (-not $Workspace) { throw '-Workspace is required with -Scope workspace' }
            $path = Join-Path $Workspace '.agents\mcp_config.json'
        } else {
            # Global file read by agy CLI, the Antigravity App and the IDE.
            $path = Join-Path $HOME '.gemini\config\mcp_config.json'
        }
        Update-JsonConfig $path $false
    }
}
