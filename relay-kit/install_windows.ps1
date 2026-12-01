<#
.SYNOPSIS
  One-click Windows + WSL2 installer for the Antigravity Multi-Model Relay Kit.
.DESCRIPTION
  Installs:
    1. WSL portable symlink ~/.aris/relay-dir -> <repo>/mcp-servers/web-md-relay
       (if invoked from an extracted Windows zip outside WSL, syncs the kit into ~/.aris/relay-kit first).
    2. Global Antigravity skills (research-relay-workflow, paper-writing-relay, gpt-web-review)
       into %USERPROFILE%\.gemini\config\skills\.
    3. Chrome Extension bundle (clean copy without any pre-existing token) into
       %USERPROFILE%\.aris\web-md-relay\chrome-extension\ with a freshly generated local token.
    4. Optional WSL2 systemd user service (web-md-relay.service) if systemd is active.
    5. Ready-to-paste mcp_config.json snippet (or automatic safe merge with -MergeMcpConfig).
#>
param(
    [string]$WslDistro = "",
    [string]$RepoWslPath = "",
    [string]$ExtInstallDir = "$env:USERPROFILE\.aris\web-md-relay\chrome-extension",
    [string]$SkillsTargetDir = "$env:USERPROFILE\.gemini\config\skills",
    [int]$Port = 18765,
    [switch]$SkipSkills,
    [switch]$SkipSystemd,
    [switch]$MergeMcpConfig
)

$ErrorActionPreference = "Stop"

function Resolve-DefaultWslDistro {
    $lines = @(wsl -l -q 2>$null | ForEach-Object { ($_ -replace "`0", "").Trim() } | Where-Object { $_ -and $_ -notmatch '^docker-desktop' })
    if ($lines.Count -gt 0) {
        return $lines[0]
    }
    return "Ubuntu-22.04"
}

function Convert-WinPathToWslPath([string]$WinPath) {
    $full = [System.IO.Path]::GetFullPath($WinPath)
    if ($full -match '^([A-Za-z]):\\(.*)$') {
        $drive = $Matches[1].ToLowerInvariant()
        $rest = ($Matches[2] -replace '\\', '/')
        return "/mnt/$drive/$rest"
    }
    throw "Cannot convert path to WSL /mnt path: $full"
}

$KitRootWin = Split-Path -Parent $PSScriptRoot
$IsInsideWsl = $false

if ($KitRootWin -match '^\\\\wsl(?:\.localhost|\$)\\([^\\]+)\\(.+)$') {
    $IsInsideWsl = $true
    if (-not $WslDistro) { $WslDistro = $Matches[1] }
    if (-not $RepoWslPath) { $RepoWslPath = "/" + ($Matches[2] -replace '\\', '/') }
}

if (-not $WslDistro) {
    $WslDistro = Resolve-DefaultWslDistro
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Antigravity Multi-Model Relay Kit - Windows/WSL Installer" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Kit Source : $KitRootWin"
Write-Host "  WSL Distro : $WslDistro"

# Verify WSL + python3 availability
$wslHome = (wsl -d $WslDistro -- bash -lc 'printf "%s" "$HOME"').Trim()
if (-not $wslHome) {
    throw "Failed to connect to WSL distro '$WslDistro'. Check 'wsl -l -v' and pass -WslDistro <name> if needed."
}
$pyVer = (wsl -d $WslDistro -- python3 --version 2>&1).Trim()
if ($LASTEXITCODE -ne 0) {
    throw "python3 is required inside WSL distro '$WslDistro'. Install with: sudo apt update && sudo apt install -y python3"
}
Write-Host "  WSL Home   : $wslHome ($pyVer)"

# [1/5] Ensure kit lives in WSL POSIX filesystem and create ~/.aris/relay-dir symlink
if (-not $IsInsideWsl -and -not $RepoWslPath) {
    Write-Host ""
    Write-Host "[1/5] Syncing extracted kit into WSL native directory ~/.aris/relay-kit..." -ForegroundColor Yellow
    $srcMnt = Convert-WinPathToWslPath $KitRootWin
    $RepoWslPath = "$wslHome/.aris/relay-kit"
    $syncCmd = @"
set -euo pipefail
mkdir -p "$RepoWslPath/mcp-servers" "$RepoWslPath/skills"
rm -rf "$RepoWslPath/mcp-servers/web-md-relay" "$RepoWslPath/mcp-servers/codex-exec"
cp -r "$srcMnt/mcp-servers/web-md-relay" "$RepoWslPath/mcp-servers/"
if [ -d "$srcMnt/mcp-servers/codex-exec" ]; then
  cp -r "$srcMnt/mcp-servers/codex-exec" "$RepoWslPath/mcp-servers/"
fi
rm -f "$RepoWslPath/mcp-servers/web-md-relay/chrome-extension/local_config.json"
find "$RepoWslPath" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
"@
    wsl -d $WslDistro -- bash -lc $syncCmd
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to copy kit files into WSL '$RepoWslPath'."
    }
} else {
    Write-Host ""
    Write-Host "[1/5] Linking existing WSL repo at $RepoWslPath..." -ForegroundColor Yellow
}

$linkCmd = @"
set -euo pipefail
if [ ! -f "$RepoWslPath/mcp-servers/web-md-relay/daemon.py" ]; then
  echo "ERROR: daemon.py not found under $RepoWslPath/mcp-servers/web-md-relay" >&2
  exit 1
fi
mkdir -p "$wslHome/.aris"
ln -sfn "$RepoWslPath/mcp-servers/web-md-relay" "$wslHome/.aris/relay-dir"
chmod +x "$RepoWslPath/mcp-servers/web-md-relay/"*.py 2>/dev/null || true
ls -ld "$wslHome/.aris/relay-dir"
"@
wsl -d $WslDistro -- bash -lc $linkCmd
if ($LASTEXITCODE -ne 0) {
    throw "Failed to create ~/.aris/relay-dir symlink in WSL."
}

# [2/5] Install global Antigravity skills
Write-Host ""
if ($SkipSkills) {
    Write-Host "[2/5] Skipping global skill installation (-SkipSkills)." -ForegroundColor DarkGray
} else {
    Write-Host "[2/5] Installing Antigravity global skills -> $SkillsTargetDir" -ForegroundColor Yellow
    New-Item -ItemType Directory -Force -Path $SkillsTargetDir | Out-Null
    $skillNames = @("research-relay-workflow", "paper-writing-relay", "gpt-web-review")
    foreach ($skill in $skillNames) {
        $srcSkill = Join-Path (Join-Path $KitRootWin "skills") $skill
        if (-not (Test-Path $srcSkill)) {
            Write-Warning "Skill folder not found in kit: $srcSkill (skipping)"
            continue
        }
        $dstSkill = Join-Path $SkillsTargetDir $skill
        New-Item -ItemType Directory -Force -Path $dstSkill | Out-Null
        Copy-Item -Path (Join-Path $srcSkill "*") -Destination $dstSkill -Recurse -Force
        Write-Host "      Installed skill: $skill" -ForegroundColor Green
    }
}

# [3/5] Install Chrome Extension + generate fresh local token & start daemon
Write-Host ""
Write-Host "[3/5] Installing Chrome Extension & generating fresh local relay token..." -ForegroundColor Yellow
$extInstaller = Join-Path $KitRootWin "mcp-servers\web-md-relay\install_windows_ext.ps1"
& $extInstaller -WslDistro $WslDistro -RepoWslPath $RepoWslPath -InstallDir $ExtInstallDir -Port $Port
if ($LASTEXITCODE -ne 0) {
    throw "install_windows_ext.ps1 failed."
}

# [4/5] Optional systemd --user auto-start service inside WSL2
Write-Host ""
if ($SkipSystemd) {
    Write-Host "[4/5] Skipping systemd user service setup (-SkipSystemd)." -ForegroundColor DarkGray
} else {
    Write-Host "[4/5] Checking WSL2 systemd --user auto-start for web-md-relay..." -ForegroundColor Yellow
    $systemdScript = @"
set -e
if command -v systemctl >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
  mkdir -p "$wslHome/.config/systemd/user" "$wslHome/.aris/web-md-relay"
  cat > "$wslHome/.config/systemd/user/web-md-relay.service" <<'EOF'
[Unit]
Description=Antigravity Web Markdown Relay Daemon (127.0.0.1:$Port)
After=network.target

[Service]
Type=simple
Environment=WEB_MD_RELAY_PORT=$Port
ExecStart=/usr/bin/python3 %h/.aris/relay-dir/daemon.py
Restart=always
RestartSec=2
StandardOutput=append:%h/.aris/web-md-relay/daemon.log
StandardError=append:%h/.aris/web-md-relay/daemon.log

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  if ! systemctl --user is-active --quiet web-md-relay.service; then
    if [ -f "$wslHome/.aris/web-md-relay/daemon.pid" ]; then
      old_pid=`$(cat "$wslHome/.aris/web-md-relay/daemon.pid" 2>/dev/null || true)
      if [ -n "`$old_pid" ] && kill -0 "`$old_pid" 2>/dev/null; then
        kill "`$old_pid" 2>/dev/null || true
        sleep 1
      fi
    fi
  fi
  systemctl --user enable --now web-md-relay.service
  systemctl --user restart web-md-relay.service
  echo "SYSTEMD_ENABLED"
else
  echo "SYSTEMD_UNAVAILABLE"
fi
"@
    $sysOut = (wsl -d $WslDistro -- bash -lc $systemdScript 2>&1 | Out-String).Trim()
    if ($sysOut -match "SYSTEMD_ENABLED") {
        Write-Host "      Enabled & started web-md-relay.service (systemd --user)." -ForegroundColor Green
    } else {
        Write-Host "      WSL2 systemd --user not active; daemon will still auto-start on demand via MCP/CLI." -ForegroundColor DarkGray
    }
}

# [5/5] Generate Antigravity mcp_config.json snippet (and optionally merge safely)
Write-Host ""
Write-Host "[5/5] Preparing Antigravity mcp_config.json entries..." -ForegroundColor Yellow
$relayMcpPath = "$wslHome/.aris/relay-dir/mcp_server.py"
$codexBridgePath = "$wslHome/.aris/relay-dir/codex_wsl_bridge.py"

$snippetObj = [ordered]@{
    mcpServers = [ordered]@{
        "web-md-relay" = [ordered]@{
            command = "wsl"
            args    = @("-d", $WslDistro, "--", "python3", $relayMcpPath)
        }
        "codex" = [ordered]@{
            command = "wsl"
            args    = @("-d", $WslDistro, "--", "python3", $codexBridgePath)
        }
    }
}
$snippetJson = $snippetObj | ConvertTo-Json -Depth 6

$samplePath = Join-Path (Split-Path -Parent $ExtInstallDir) "mcp_config.relay-kit.sample.json"
[System.IO.File]::WriteAllText($samplePath, $snippetJson, [System.Text.UTF8Encoding]::new($false))

$targetMcpConfig = "$env:USERPROFILE\.gemini\config\mcp_config.json"
if ($MergeMcpConfig) {
    $cfgDir = Split-Path -Parent $targetMcpConfig
    New-Item -ItemType Directory -Force -Path $cfgDir | Out-Null
    $existing = [ordered]@{ mcpServers = [ordered]@{} }
    if (Test-Path $targetMcpConfig) {
        $bakPath = "$targetMcpConfig.bak.$(Get-Date -Format 'yyyyMMdd_HHmmss')"
        Copy-Item -LiteralPath $targetMcpConfig -Destination $bakPath -Force
        Write-Host "      Backed up existing mcp_config.json -> $bakPath" -ForegroundColor DarkGray
        $parsed = Get-Content -LiteralPath $targetMcpConfig -Raw | ConvertFrom-Json
        if ($parsed -and $parsed.mcpServers) {
            foreach ($p in $parsed.mcpServers.PSObject.Properties) {
                $existing.mcpServers[$p.Name] = $p.Value
            }
        }
    }
    $existing.mcpServers["web-md-relay"] = $snippetObj.mcpServers["web-md-relay"]
    $existing.mcpServers["codex"] = $snippetObj.mcpServers["codex"]
    $mergedJson = $existing | ConvertTo-Json -Depth 8
    [System.IO.File]::WriteAllText($targetMcpConfig, $mergedJson, [System.Text.UTF8Encoding]::new($false))
    Write-Host "      Merged 'web-md-relay' and 'codex' into $targetMcpConfig" -ForegroundColor Green
} else {
    Write-Host "      Saved sample config -> $samplePath" -ForegroundColor Cyan
    Write-Host "      Add these two entries into $targetMcpConfig (or re-run with -MergeMcpConfig):" -ForegroundColor Cyan
    Write-Host ""
    Write-Host $snippetJson
}

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Install Complete! Final 2 manual steps:" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  1. Chrome -> chrome://extensions -> Developer mode ON -> Load unpacked:"
Write-Host "     $ExtInstallDir" -ForegroundColor Cyan
Write-Host "     (Badge should turn green 'ON' automatically.)"
Write-Host "  2. Restart Antigravity after updating mcp_config.json."
Write-Host "  3. Read RELAY_KIT_GUIDE_CN.md for daily usage & optional Codex multi-account setup."
