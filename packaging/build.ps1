# dist\BilgeKagan (uygulama) ve dist\BilgeKagan-Setup-<surum>.exe (kurulum) uretir.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$python = "$root\.venv\Scripts\python.exe"
& $python -m PyInstaller --noconfirm --distpath "$root\dist" --workpath "$root\build" "$PSScriptRoot\bilge-kagan.spec"
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$version = & $python -c "import bilge_kagan; print(bilge_kagan.__version__)"
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw 'Inno Setup 6 kurulu degil: winget install JRSoftware.InnoSetup' }
& $iscc "/DVersion=$version" "$PSScriptRoot\setup.iss"
exit $LASTEXITCODE
