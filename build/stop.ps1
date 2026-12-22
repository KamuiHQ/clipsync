# Stops every running copy of ClipSync before installation (ASCII only: Windows PowerShell 5 reads it without BOM).
# Exit code 0 - nothing is running, 1 - something could not be closed.
param([string]$AppDir)
$ErrorActionPreference = 'SilentlyContinue'

function Find-ClipSync {
    Get-CimInstance Win32_Process | Where-Object {
        $_.Name -eq 'ClipSync.exe' -or
        ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($AppDir + '\', 'OrdinalIgnoreCase')) -or
        ($_.Name -like 'python*.exe' -and $_.CommandLine -like '*\.clipsync\clipsync.py*')
    }
}

for ($i = 0; $i -lt 20; $i++) {
    $left = @(Find-ClipSync)
    if ($left.Count -eq 0) { Start-Sleep -Milliseconds 300; if (@(Find-ClipSync).Count -eq 0) { exit 0 } }
    foreach ($p in $left) { Stop-Process -Id $p.ProcessId -Force }
    Start-Sleep -Milliseconds 400
}
exit 1
