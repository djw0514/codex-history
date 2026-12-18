# Extract an administrative image without installing the app or changing shortcuts.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$dist = & python -B -c "import sys; sys.path.insert(0,sys.argv[1]); from build_exe import DIST; print(DIST)" $PSScriptRoot
if ($LASTEXITCODE -ne 0 -or !$dist) { throw 'Could not determine the distribution directory' }
$msi = @(Get-ChildItem -LiteralPath $dist -File -Filter '*.msi')
if ($msi.Count -ne 1) { throw 'Expected one installer' }
$exe = [IO.Path]::ChangeExtension($msi[0].FullName, '.exe')
$target = Join-Path $root ('build\extracted-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $target | Out-Null
$log = Join-Path $target 'msiexec.log'
$arguments = '/a "{0}" /qn /norestart TARGETDIR="{1}" /L*v "{2}"' -f $msi[0].FullName, $target, $log
$p = Start-Process -FilePath "$env:SystemRoot\System32\msiexec.exe" -ArgumentList $arguments -WindowStyle Hidden -PassThru
if (!$p.WaitForExit(120000)) { throw "MSI extraction timed out. See $log" }
if ($p.ExitCode -ne 0) { throw "MSI extraction failed ($($p.ExitCode)). See $log" }
$payload = @(Get-ChildItem -LiteralPath $target -Recurse -File -Filter 'CodexHistory.exe')
if ($payload.Count -ne 1 -or (Get-FileHash -LiteralPath $payload[0].FullName).Hash -ne (Get-FileHash -LiteralPath $exe).Hash) {
    throw 'The installer payload differs from the portable executable'
}
Write-Output 'Verified the installer payload against the standalone EXE.'
