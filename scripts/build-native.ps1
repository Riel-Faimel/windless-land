param(
    [switch]$Inplace,
    [string]$OutputDir = "dist",
    [switch]$Install
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $env:PYTHONIOENCODING = 'utf-8'
    if ($Inplace) {
        python setup.py build_ext --inplace
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        python -c "from adventure.native import status; print(status()); raise SystemExit(0 if status()['available'] else 1)"
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        Write-Host 'Native extension built in place.'
        exit 0
    }

    $wheelDir = Join-Path $root $OutputDir
    New-Item -ItemType Directory -Force -Path $wheelDir | Out-Null
    # bdist_wheel is provided by setuptools and does not depend on the optional
    # PyPA build/wheel packages.  (The PEP 517 hooks in pyproject.toml remain
    # available for pip/build frontends as well.)
    $before = @(Get-ChildItem -LiteralPath $wheelDir -Filter 'yam_adventure-*.whl' -ErrorAction SilentlyContinue | ForEach-Object FullName)
    python setup.py bdist_wheel --dist-dir $wheelDir
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $wheel = Get-ChildItem -LiteralPath $wheelDir -Filter 'yam_adventure-*.whl' |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $wheel) { throw 'bdist_wheel did not produce a yam_adventure wheel.' }
    Write-Host "Built wheel: $($wheel.FullName)"
    if ($Install) {
        python -m pip install --no-deps --force-reinstall $wheel.FullName
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        Write-Host 'Installed wheel into the current Python environment.'
    }
} finally {
    Pop-Location
}
