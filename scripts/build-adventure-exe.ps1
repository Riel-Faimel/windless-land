param(
    [switch]$Msix,
    [switch]$RegenerateAssets
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $env:PYTHONIOENCODING = 'utf-8'
    $assets = @(
        'packaging\windows\adventure.ico',
        'packaging\msix\Assets\Square150x150Logo.png',
        'packaging\msix\Assets\Square44x44Logo.png',
        'packaging\msix\Assets\StoreLogo.png'
    )
    $missing = $assets | Where-Object { -not (Test-Path $_) }
    if ($RegenerateAssets -or $missing) {
        $env:QT_QPA_PLATFORM = 'offscreen'
        python scripts\adventure-packaging-assets.py
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }

    # The accelerator is optional for source runs (Python fallback) but the
    # distributable build must include it.  A missing extension would otherwise
    # only show up as a silent Python-fallback performance regression in the
    # frozen app.
    python -c "from adventure.native import status; info=status(); print('native acceleration:', info); raise SystemExit(0 if info['available'] else 1)"
    if ($LASTEXITCODE -ne 0) {
        throw 'Native extension is not importable. Run scripts\build-native.ps1 -Inplace before building the exe.'
    }

    python -m PyInstaller --noconfirm --clean packaging\adventure.spec
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $bundleDir = Join-Path $root 'dist\YamAdventure'
    $bundleExe = Join-Path $bundleDir 'YamAdventure.exe'
    $bundleInternal = Join-Path $bundleDir '_internal'
    if (-not (Test-Path $bundleExe) -or -not (Test-Path $bundleInternal)) {
        throw 'PyInstaller finished without producing dist\YamAdventure\YamAdventure.exe and _internal.'
    }

    # Keep the established dist\YamAdventure.exe launch path by hoisting the
    # onedir bundle one level: exe and _internal must still be siblings.
    $targetExe = Join-Path $root 'dist\YamAdventure.exe'
    $targetInternal = Join-Path $root 'dist\_internal'
    if (Test-Path $targetExe) { Remove-Item -LiteralPath $targetExe -Force }
    if (Test-Path $targetInternal) {
        Remove-Item -LiteralPath $targetInternal -Recurse -Force
    }
    Move-Item -LiteralPath $bundleExe -Destination $targetExe
    Move-Item -LiteralPath $bundleInternal -Destination $targetInternal
    if ((Get-ChildItem -LiteralPath $bundleDir -Force | Measure-Object).Count -eq 0) {
        Remove-Item -LiteralPath $bundleDir -Force
    }
    Write-Host "Built: $targetExe (+ $targetInternal)"

    if ($Msix) {
        $stage = Join-Path $root 'dist\msix'
        if (Test-Path $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
        New-Item -ItemType Directory -Path $stage | Out-Null
        Copy-Item -LiteralPath (Join-Path $root 'packaging\msix\AppxManifest.xml') -Destination $stage
        Copy-Item -LiteralPath (Join-Path $root 'dist\YamAdventure.exe') -Destination $stage
        Copy-Item -LiteralPath (Join-Path $root 'dist\_internal') -Destination (Join-Path $stage '_internal') -Recurse
        Copy-Item -LiteralPath (Join-Path $root 'packaging\msix\Assets') -Destination $stage -Recurse
        Write-Host "MSIX layout prepared at: $stage"
        Write-Host 'Edit Identity/@Publisher in AppxManifest.xml to match your signing certificate before packaging.'
    }
} finally {
    Pop-Location
}
