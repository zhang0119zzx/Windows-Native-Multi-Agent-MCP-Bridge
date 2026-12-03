#Requires -Version 5.1
<#
.SYNOPSIS
  Health report for AgentBridge and every configured agent CLI (no model quota is used, except CodeBuddy's login check: one minimal model request, cached for an hour).
.PARAMETER McpTest
  Also start the server over MCP STDIO and call list_agents / health_check through a real MCP client.
.PARAMETER Json
  Print the raw JSON report.
#>
[CmdletBinding()]
param(
    [string]$Supervisor,
    [string]$Config,
    [string]$DataDir,
    [switch]$McpTest,
    [switch]$Json
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Py)) { Write-Host 'ERROR: .venv missing; run scripts\install.ps1 first' -ForegroundColor Red; exit 1 }

$cliArgs = @()
if ($Supervisor) { $cliArgs += @('--supervisor', $Supervisor) }
if ($Config) { $cliArgs += @('--config', $Config) }
if ($DataDir) { $cliArgs += @('--data-dir', $DataDir) }

$prev = [Console]::OutputEncoding
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try {
    $raw = & $Py -X utf8 -m agent_bridge doctor @cliArgs 2>$null | Out-String
    if ($LASTEXITCODE -ne 0) { Write-Host 'ERROR: doctor failed (run with -Verbose or check the config)' -ForegroundColor Red; exit 1 }
    if ($Json) { $raw; } else {
        $report = $raw | ConvertFrom-Json
        $b = $report.bridge
        Write-Host "AgentBridge $($b.version)  data_dir=$($b.data_dir)"
        Write-Host "config=$($b.config_file)  supervisor=$($b.supervisor)  job_objects=$($b.job_objects)  $($b.git)"
        $report.agents | Select-Object agent, status, version, authenticated, executable, detail | Format-Table -AutoSize -Wrap | Out-String -Width 220 | Write-Host
        foreach ($w in $report.warnings) { Write-Host "warning: $w" -ForegroundColor Yellow }
    }
    if ($McpTest) {
        Write-Host '== MCP STDIO connectivity test =='
        $st = & $Py -X utf8 -m agent_bridge selftest @cliArgs 2>$null | Out-String
        if ($LASTEXITCODE -ne 0) { Write-Host 'ERROR: MCP selftest failed' -ForegroundColor Red; exit 1 }
        $t = $st | ConvertFrom-Json
        Write-Host "connection=$($t.mcp_connection) tools=$($t.tool_count) list_agents=$($t.list_agents_ok) health_check=$($t.health_check_ok)"
    }
} finally {
    [Console]::OutputEncoding = $prev
}
