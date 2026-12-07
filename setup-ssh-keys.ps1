# One-time setup: lets this PC log in to each Pi without a password, which the dashboard needs.
#   .\setup-ssh-keys.ps1            set up every Pi in config.json
#   .\setup-ssh-keys.ps1 matrix     set up just one (by its id)
# It asks for each Pi's password once. Pis that already work are skipped.
param([string]$Only)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$cfgFile = if (Test-Path .\config.json) { '.\config.json' } else { '.\config.example.json' }
$cfg = Get-Content $cfgFile -Raw | ConvertFrom-Json

$key = Join-Path $env:USERPROFILE '.ssh\id_ed25519'
if (-not (Test-Path $key)) {
    Write-Host 'Creating an SSH key for this PC (press Enter at the passphrase prompts for no passphrase)...'
    New-Item -ItemType Directory -Force (Split-Path $key) | Out-Null
    ssh-keygen -t ed25519 -f $key -C "$env:USERNAME@$env:COMPUTERNAME pi-dashboard"
}
$pub = (Get-Content "$key.pub" -Raw).Trim()

foreach ($pi in $cfg.pis) {
    if ($Only -and $pi.id -ne $Only) { continue }
    $target = "$($pi.user)@$($pi.host)"
    $portArgs = @(); if ($pi.port) { $portArgs = @('-p', "$($pi.port)") }
    Write-Host "==> $($pi.name)  ($target)"

    ssh @portArgs -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new $target true 2>$null
    if ($LASTEXITCODE -eq 0) { Write-Host '    already set up' -ForegroundColor Green; continue }

    Write-Host "    Enter the password for $target when asked:"
    $pub | ssh @portArgs -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new $target `
        "mkdir -p ~/.ssh && chmod 700 ~/.ssh && tr -d '\r' >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
    ssh @portArgs -o BatchMode=yes -o ConnectTimeout=5 $target true 2>$null
    if ($LASTEXITCODE -eq 0) { Write-Host '    done' -ForegroundColor Green }
    else { Write-Host '    still asking for a password - check the host and user in the dashboard settings' -ForegroundColor Yellow }
}
