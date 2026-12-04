# Bootstrap a PRIVATE GitHub repo for investment-agent, push code + encrypted state,
# and upload all required GitHub Actions secrets without printing secret values.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File investment-agent\scripts\setup_github_actions.ps1
#   powershell -ExecutionPolicy Bypass -File investment-agent\scripts\setup_github_actions.ps1 -DisableLocalTask

param(
    [string]$RepoName = "investment-agent",
    [switch]$DisableLocalTask
)

# Keep 'Continue' so PowerShell 5.1 does not turn normal git/gh stderr progress
# messages into terminating NativeCommandError exceptions; check $LASTEXITCODE instead.
$ErrorActionPreference = "Continue"

$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Python = Join-Path $ProjectDir ".venv\Scripts\python.exe"

function Assert-Ok {
    param([string]$Step)
    if ($LASTEXITCODE -ne 0) {
        throw "$Step failed with exit code $LASTEXITCODE"
    }
}

if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
    throw "GitHub CLI (gh) is not installed. Install from https://cli.github.com/"
}

$null = gh auth status 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "GitHub CLI is not authenticated. Run: gh auth refresh -h github.com (or gh auth login)"
}

if (-not (Test-Path $Python)) {
    throw "Virtual environment python not found at $Python."
}

Push-Location $ProjectDir
try {
    # 1. Initialize standalone git repo inside investment-agent/
    if (-not (Test-Path ".git")) {
        git init -b main
        Assert-Ok "git init"
    }

    # Safety check: never stage secrets or raw data
    foreach ($forbidden in @(".env", "config/profile.yaml", "data/portfolio.db", "state.enc")) {
        if (Test-Path $forbidden) {
            git check-ignore -q $forbidden
            if ($LASTEXITCODE -ne 0) {
                throw "Safety abort: $forbidden is not ignored by .gitignore!"
            }
        }
    }

    git add -A
    Assert-Ok "git add"
    $staged = git diff --cached --name-only
    if ($staged) {
        git commit -m "Invest Agent: weekly cloud report + auto broker email scanner"
        Assert-Ok "git commit"
    }

    # 2. Create PRIVATE GitHub repo if origin doesn't exist yet
    $hasOrigin = (git remote) -contains "origin"
    if (-not $hasOrigin) {
        gh repo create $RepoName --private --source . --remote origin --push
        Assert-Ok "gh repo create"
    } else {
        git push -u origin main
        Assert-Ok "git push origin main"
    }

    $OriginUrl = (git remote get-url origin).Trim()

    # 3. Generate or reuse STATE_ENCRYPTION_KEY in Windows Credential Manager
    $StateKey = (& $Python -c "import secrets; from invest_agent.secrets import get_secret, set_secret; k = get_secret('state_encryption_key') or secrets.token_urlsafe(32); set_secret('state_encryption_key', k); print(k)").Trim()
    Assert-Ok "State key lookup"

    # 4. Pack local portfolio.db + profile.yaml + latest reports and push to orphan 'state' branch
    $TempEnc = Join-Path $env:TEMP "invest-agent-state.enc"
    $TempRepo = Join-Path $env:TEMP "invest-agent-state-repo"
    if (Test-Path $TempRepo) { Remove-Item $TempRepo -Recurse -Force }

    $env:STATE_ENCRYPTION_KEY = $StateKey
    & $Python -m invest_agent state pack --out $TempEnc
    Assert-Ok "invest-agent state pack"
    Remove-Item Env:\STATE_ENCRYPTION_KEY -ErrorAction SilentlyContinue

    $stateExists = git ls-remote --heads $OriginUrl state
    if ($stateExists) {
        git clone --depth 1 --branch state $OriginUrl $TempRepo
        Assert-Ok "git clone state branch"
    } else {
        New-Item -ItemType Directory -Path $TempRepo | Out-Null
        Push-Location $TempRepo
        git init -b state
        Assert-Ok "git init state branch"
        git remote add origin $OriginUrl
        Assert-Ok "git remote add origin"
        Pop-Location
    }

    Copy-Item $TempEnc (Join-Path $TempRepo "state.enc") -Force
    Push-Location $TempRepo
    try {
        git add state.enc
        Assert-Ok "git add state.enc"
        git diff --cached --quiet
        if ($LASTEXITCODE -ne 0) {
            git commit -m "Upload encrypted portfolio state"
            Assert-Ok "git commit state"
            git push -u origin state
            Assert-Ok "git push origin state"
        }
    }
    finally {
        Pop-Location
    }
    Remove-Item $TempEnc -Force -ErrorAction SilentlyContinue
    Remove-Item $TempRepo -Recurse -Force -ErrorAction SilentlyContinue

    # 5. Load .env and keyring secrets -> upload via stdin (never echoed)
    $EnvMap = @{}
    $EnvFile = Join-Path $ProjectDir ".env"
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

    $SecretsToSet = [ordered]@{
        "STATE_ENCRYPTION_KEY"        = $StateKey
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
        "SEC_USER_AGENT"              = $EnvMap["SEC_USER_AGENT"]
        "GEMINI_API_KEY"              = $EnvMap["GEMINI_API_KEY"]
    }

    foreach ($kv in $SecretsToSet.GetEnumerator()) {
        if ($kv.Value) {
            $kv.Value | gh secret set $kv.Key
            Assert-Ok "gh secret set $($kv.Key)"
            Write-Host "Uploaded secret: $($kv.Key)"
        } else {
            Write-Host "Skipped empty secret: $($kv.Key)"
        }
    }

    if ($DisableLocalTask) {
        Unregister-ScheduledTask -TaskName "InvestAgent-AutoRun" -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "Disabled local Windows task: InvestAgent-AutoRun"
    }

    Write-Host ""
    Write-Host "Setup complete! Test your weekly cloud workflow anytime with:"
    Write-Host "  gh workflow run weekly-report.yml"
}
finally {
    Pop-Location
}
