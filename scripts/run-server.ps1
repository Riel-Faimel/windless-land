param(
    [int]$Port = 47901,
    [string]$Bind = '127.0.0.1',
    [string]$DataDir = ''
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $DataDir) { $DataDir = Join-Path $root 'plugin\data' }
$binary = Join-Path $root 'plugin\bin\yam-server.exe'
if (-not (Test-Path $binary)) {
    throw "Missing $binary. Run scripts\build.ps1 first."
}
$resolvedData = [System.IO.Path]::GetFullPath($DataDir)
Write-Host ("Starting yam-gomoku at http://{0}:{1} (data: {2})" -f $Bind, $Port, $resolvedData)
& $binary -addr ("{0}:{1}" -f $Bind, $Port) -data $resolvedData
