# Copies your local .env + Windows Credential Manager Plaid tokens to the Windows clipboard
# in KEY=VALUE format ready to paste into Antigravity Remote Project -> Environment variables.
# NEVER prints any secret values to the terminal.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File investment-agent\scripts\copy_remote_env.ps1

$ErrorActionPreference = "Stop"

$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Python = Join-Path $ProjectDir ".venv\Scripts\python.exe"
$EnvFile = Join-Path $ProjectDir ".env"

if (-not (Test-Path $Python)) {
    throw "Virtual environment python not found at $Python."
}

$EnvMap = @{}
if (Test-Path $EnvFile) {
    foreach ($line in Get-Content $EnvFile) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#") -or -not $trimmed.Contains("=")) { continue }
        $idx = $trimmed.IndexOf("=")
        $k = $trimmed.Substring(0, $idx).Trim()
        $v = $trimmed.Substring($idx + 1).Trim()
        if (($v.StartsWith('"') -and $v.EndsWith('"')) -or ($v.StartsWith("'") -and $v.EndsWith("'"))) {
            $v = $v.Substring(1, $v.Length - 2)
        }
        $EnvMap[$k] = $v
    }
}

$FidelityToken = (& $Python -c "from invest_agent.secrets import get_secret; print(get_secret('plaid_access_token:fidelity') or '')").Trim()
$VanguardToken = (& $Python -c "from invest_agent.secrets import get_secret; print(get_secret('plaid_access_token:vanguard') or '')").Trim()

$RemoteVars = [ordered]@{
    "INVEST_AGENT_PROFILE"        = "/home/antigravity/upload/profile.yaml"
    "LLM_BACKEND"                 = "none"
    "LLM_SHARE_DOLLARS"           = "true"
    "IMAP_SCAN_BROKER_EMAILS"     = "true"
    "SEC_USER_AGENT"              = $EnvMap["SEC_USER_AGENT"]
    "PLAID_CLIENT_ID"             = $EnvMap["PLAID_CLIENT_ID"]
    "PLAID_SECRET"                = $EnvMap["PLAID_SECRET"]
    "PLAID_ENV"                   = $EnvMap["PLAID_ENV"]
    "PLAID_ACCESS_TOKEN_FIDELITY" = $FidelityToken
    "PLAID_ACCESS_TOKEN_VANGUARD" = $VanguardToken
    "SMTP_HOST"                   = $EnvMap["SMTP_HOST"]
    "SMTP_PORT"                   = $EnvMap["SMTP_PORT"]
    "SMTP_USER"                   = $EnvMap["SMTP_USER"]
    "SMTP_PASSWORD"               = $EnvMap["SMTP_PASSWORD"]
    "SMTP_TO"                     = $EnvMap["SMTP_TO"]
}

$Lines = @()
$ExportedNames = @()
foreach ($kv in $RemoteVars.GetEnumerator()) {
    if ($kv.Value) {
        $Lines += "$($kv.Key)=$($kv.Value)"
        $ExportedNames += $kv.Key
    }
}

($Lines -join "`n") | Set-Clipboard

Write-Host "Copied $($ExportedNames.Count) environment variables to your clipboard (nothing printed)."
Write-Host "Included keys: $($ExportedNames -join ', ')"
Write-Host ""
Write-Host "Next: In Antigravity -> Remote Project Settings -> Environment -> + Add variable:"
Write-Host "  Name:  Invest Agent Env"
Write-Host "  Key:   INVEST_AGENT_ENV"
Write-Host "  Value: Press Ctrl+V (multiline), then click Save Variable"
