$ErrorActionPreference = "Stop"

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

$PyInstallerDist = Join-Path $Root "build/windows-dist"
$PyInstallerWork = Join-Path $Root "build/pyinstaller-windows"
$Stage = Join-Path $Root "build/windows-portable/ghosdr-windows-x86_64"
$OutputDir = Join-Path $Root "dist"
$Zip = Join-Path $OutputDir "ghosdr-windows-x86_64-portable.zip"

Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $PyInstallerDist, $PyInstallerWork, $Stage
Remove-Item -Force -ErrorAction SilentlyContinue $Zip
New-Item -ItemType Directory -Force -Path $Stage, $OutputDir | Out-Null

& uv run --group packaging pyinstaller (Join-Path $Root "packaging/ghosdr.spec") `
    --distpath $PyInstallerDist `
    --workpath $PyInstallerWork `
    --noconfirm `
    --clean
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

$BuiltApp = Join-Path $PyInstallerDist "ghosdr"
Copy-Item -Path (Join-Path $BuiltApp "*") -Destination $Stage -Recurse -Force

# Windows Explorer still enforces the classic 260-character MAX_PATH limit when
# extracting a ZIP. Check archive-relative paths (including the top-level
# folder) against a budget that leaves room for the user's extraction folder, so
# a dependency update cannot silently reintroduce the "path too long" failure.
$MaxRelativePath = 180
$MaxNameLength = 100
$StageParent = Split-Path $Stage -Parent
$tooLong = Get-ChildItem -Path $Stage -Recurse -File | ForEach-Object {
    $relative = [IO.Path]::GetRelativePath($StageParent, $_.FullName)
    $names = $relative -split '[\\/]'
    $longestName = ($names | ForEach-Object { $_.Length } | Measure-Object -Maximum).Maximum
    if ($relative.Length -gt $MaxRelativePath -or $longestName -gt $MaxNameLength) {
        [PSCustomObject]@{
            Length = $relative.Length
            LongestName = $longestName
            Path = $relative
        }
    }
}
if ($tooLong) {
    $tooLong | Sort-Object Length -Descending | Format-Table -AutoSize | Out-String | Write-Host
    throw "Portable ZIP has paths longer than $MaxRelativePath characters or names longer than $MaxNameLength characters"
}

# pyrtlsdrlib ships the RTL-SDR DLL inside its package. Fail the build if
# PyInstaller omitted it, rather than shipping a portable app that cannot see
# a dongle on a machine without a system RTL-SDR install.
$rtlDll = Get-ChildItem -Path $Stage -Recurse -Filter "librtlsdr_*.dll" -ErrorAction SilentlyContinue |
    Where-Object Name -like "*_w64_*.dll" |
    Select-Object -First 1
if (-not $rtlDll) {
    throw "PyInstaller did not bundle the 64-bit librtlsdr DLL from pyrtlsdrlib"
}

@"
ghosdr portable build

Run ghosdr.exe from this folder. Qt/PySide6 is bundled, so no WebView2
runtime or Python installation is required. Keep ghosdr.exe next to its
_internal folder.
"@ | Set-Content -Path (Join-Path $Stage "README.txt") -Encoding UTF8

Compress-Archive -Path $Stage -DestinationPath $Zip -Force

Write-Host "Built $Zip"
