param([switch]$CheckOnly)

$ErrorActionPreference = 'Stop'
$candidates = @(
    (Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'),
    (Join-Path $env:LOCALAPPDATA 'Python\bin\pythonw.exe')
)

foreach ($root in @('HKCU:\Software\Python\PythonCore', 'HKLM:\Software\Python\PythonCore')) {
    foreach ($version in @(Get-ChildItem -LiteralPath $root -ErrorAction SilentlyContinue)) {
        $key = Get-Item -LiteralPath ($version.PSPath + '\InstallPath') -ErrorAction SilentlyContinue
        if ($null -ne $key) {
            $install = $key.GetValue('')
            if ($install) { $candidates += Join-Path $install 'pythonw.exe' }
        }
    }
}
foreach ($command in @(Get-Command pythonw.exe -All -ErrorAction SilentlyContinue)) {
    if ($command.Source -notlike '*\WindowsApps\*') {
        $candidates += $command.Source
    }
}
$candidates += (Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\pythonw.exe')
$pythonw = $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } |
    Select-Object -First 1
if (-not $pythonw) {
    throw 'Python GUI runtime not found. Install Python 3.10+ and dependencies from requirements.txt.'
}
if ($CheckOnly) {
    [pscustomobject]@{ Pythonw = $pythonw; Script = (Join-Path $PSScriptRoot 'SurfaceBatteryWidgetV10.py') }
    return
}
$script = Join-Path $PSScriptRoot 'SurfaceBatteryWidgetV10.py'
$process = Start-Process -FilePath $pythonw -ArgumentList ('"{0}"' -f $script) `
    -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru
Start-Sleep -Milliseconds 500
if ($process.HasExited -and $process.ExitCode -ne 0) {
    throw "Widget exited with code $($process.ExitCode). See SurfaceBatteryWidgetV10.log."
}
