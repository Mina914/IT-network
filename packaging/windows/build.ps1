# Build NetMon.exe and the installer on a Windows PC (the GitHub workflow does the same).
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
# Needs Python 3.11+ and, for the installer, Inno Setup 6 (https://jrsoftware.org/isinfo.php).
$ErrorActionPreference = "Stop"
Set-Location (Resolve-Path "$PSScriptRoot\..\..")

if (-not (Test-Path .venv-build)) { python -m venv .venv-build }
$py = ".venv-build\Scripts\python.exe"
& $py -m pip install --upgrade pip
& $py -m pip install -r requirements.txt pyinstaller pytest httpx
& $py -m pytest -q
if ($LASTEXITCODE) { throw "tests failed" }

& $py -m PyInstaller --noconfirm --clean packaging\windows\netmon.spec
$version = & $py -c "import netmon; print(netmon.__version__)"

$iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($iscc) {
    & $iscc "/DAppVersion=$version" packaging\windows\netmon.iss
    Write-Host "Installer: dist\NetMon-Setup-$version.exe"
} else {
    Write-Host "Inno Setup not found: only the portable folder dist\NetMon was built."
}
Compress-Archive -Force -Path dist\NetMon -DestinationPath "dist\NetMon-portable-$version.zip"
Write-Host "Portable zip: dist\NetMon-portable-$version.zip"
