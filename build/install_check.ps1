# CI: install, start the app, install again over the running copy. Old processes must be gone, files replaced.
$ErrorActionPreference = 'Stop'
$setup = "$PWD\dist\ClipSync-Setup.exe"
$app = "$env:LOCALAPPDATA\Programs\ClipSync\ClipSync.exe"

function Install($n) {
    $p = Start-Process $setup -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=$PWD\install-$n.log" -Wait -PassThru
    if ($p.ExitCode -ne 0) { Get-Content "$PWD\install-$n.log" -Tail 40; throw "install $n failed: $($p.ExitCode)" }
}

Install 1
Start-Process $app
Start-Sleep 10
$old = @(Get-Process ClipSync -ErrorAction SilentlyContinue)
Write-Host "running before update: $($old.Count)"
if ($old.Count -lt 2) { throw 'expected two ClipSync processes' }
Install 2
Start-Sleep 4      # the tray process restarts its window after 2 s, so wait longer than that
$left = @(Get-Process ClipSync -ErrorAction SilentlyContinue)
Write-Host "running after update: $($left.Count)"
if ($left.Count -ne 0) { throw 'installer did not close ClipSync' }
if (-not (Select-String -Path "$HOME\.clipsync\clipsync.log" -Pattern 'quit.request' -Quiet)) { throw 'app ignored quit.request' }
Write-Host 'OK: installer closes ClipSync, app quits by itself'
