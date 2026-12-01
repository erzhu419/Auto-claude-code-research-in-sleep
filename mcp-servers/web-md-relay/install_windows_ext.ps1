param(
    [string]$WslDistro = "",
    [string]$RepoWslPath = "",
    [string]$InstallDir = "$env:USERPROFILE\.aris\web-md-relay\chrome-extension",
    [int]$Port = 18765
)

$ErrorActionPreference = "Stop"

# Auto-detect WSL distro & repo POSIX path when launched from \\wsl.localhost\<distro>\...
if (-not $WslDistro -or -not $RepoWslPath) {
    $scriptPath = $PSScriptRoot
    if ($scriptPath -match '^\\\\wsl(?:\.localhost|\$)\\([^\\]+)\\(.+?)\\mcp-servers\\web-md-relay$') {
        if (-not $WslDistro) { $WslDistro = $Matches[1] }
        if (-not $RepoWslPath) { $RepoWslPath = "/" + ($Matches[2] -replace '\\', '/') }
    }
}
if (-not $WslDistro) {
    $WslDistro = "Ubuntu-22.04"
}
if (-not $RepoWslPath) {
    $RepoWslPath = (wsl -d $WslDistro -- bash -lc 'printf "%s" "$HOME/Auto-claude-code-research-in-sleep"').Trim()
}

Write-Host "[1/3] Starting/verifying WSL relay daemon and generating local token..."
Write-Host "      WSL Distro : $WslDistro"
Write-Host "      Repo (WSL) : $RepoWslPath"
$token = (wsl -d $WslDistro -- python3 -c "
import sys
sys.path.insert(0, '$RepoWslPath/mcp-servers/web-md-relay')
import daemon, client_lib
tok = daemon.load_or_create_token()
client_lib.ensure_daemon_running()
print(tok)
").Trim()

if (-not $token) {
    throw "Failed to obtain relay token from WSL."
}

Write-Host "[2/3] Syncing Chrome extension bundle to local Windows NTFS folder..."
$srcDir = Join-Path $PSScriptRoot "chrome-extension"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Get-ChildItem -Path $srcDir -File | Where-Object { $_.Name -ne "local_config.json" } | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $InstallDir $_.Name) -Force
}

Write-Host "[3/3] Writing local_config.json (local-only, outside git)..."
$cfg = @{
    port  = $Port
    token = $token
} | ConvertTo-Json
[System.IO.File]::WriteAllText((Join-Path $InstallDir "local_config.json"), $cfg, [System.Text.UTF8Encoding]::new($false))

Write-Host ""
Write-Host "Done! Next (one-time in Chrome):" -ForegroundColor Green
Write-Host "  1. Open chrome://extensions and enable 'Developer mode' (top right)."
Write-Host "  2. Click 'Load unpacked' and select:"
Write-Host "     $InstallDir" -ForegroundColor Cyan
Write-Host "  3. Extension badge should turn green 'ON' immediately (auto-loaded token)."
