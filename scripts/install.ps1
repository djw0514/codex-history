# Register launchers for the current checkout without copying Python source or changing PATH.
[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$Python = 'python.exe',
    [string]$BinDir = (Join-Path $env:APPDATA 'npm')
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$pythonExe = (Get-Command -Name $Python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$pythonw = Join-Path (Split-Path -Parent $pythonExe) 'pythonw.exe'
if (!(Test-Path -LiteralPath $pythonw -PathType Leaf)) { throw "找不到 $pythonw" }
& $pythonExe -I -B -c 'import sqlite3, tkinter, sys; sys.exit(0 if sys.version_info >= (3,10) else 1)'
if ($LASTEXITCODE) { throw '需要带 tkinter 和 sqlite3 的 Python 3.10 或更新版本。' }
& $pythonExe -I -B $root --help
if ($LASTEXITCODE) { throw '无法启动项目。' }

$dir = Join-Path $env:LOCALAPPDATA 'CodexHistory'
$desktop = [Environment]::GetFolderPath('DesktopDirectory')
$menu = Join-Path $desktop 'Codex 全部历史.lnk'
$link = Join-Path $dir 'codex-history.lnk'
$command = Join-Path $BinDir 'codex-history.cmd'
$template = Join-Path $PSScriptRoot 'codex-history.cmd'
$description = 'Codex History | 打开本机全部历史会话'
$shell = New-Object -ComObject WScript.Shell
foreach ($file in @($link, $menu)) {
    if (Test-Path -LiteralPath $file) {
        $old = $shell.CreateShortcut($file)
        $oldArgs = '-I -B "' + (Join-Path $dir 'history.py') + '"'
        if ($old.Description -ne $description -and $old.Arguments -ne $oldArgs) {
            throw "已有其他快捷方式，未覆盖 $file"
        }
    }
}
if (Test-Path -LiteralPath $command) {
    $oldCmd = (Get-Content -LiteralPath $command -Raw).Trim()
    $legacy = 'start "" /D "%LOCALAPPDATA%\CodexHistory" "%USERPROFILE%\MiniConda3\pythonw.exe" -I -B "%LOCALAPPDATA%\CodexHistory\history.py"'
    if ($oldCmd -ne (Get-Content -LiteralPath $template -Raw).Trim() -and
        ($oldCmd -replace "`r`n", "`n") -ne ("@echo off" + [char]10 + $legacy)) {
        throw "已有其他命令，未覆盖 $command"
    }
}

if (!$PSCmdlet.ShouldProcess($root, '注册桌面快捷方式和 codex-history 命令')) { return }
foreach ($target in @($dir, $BinDir)) {
    if (!(Test-Path -LiteralPath $target)) { New-Item -ItemType Directory -Path $target | Out-Null }
}
$existing = @($menu, $command, $link) | Where-Object {Test-Path -LiteralPath $_}
if ($existing) {
    $backup = Join-Path $dir ('backups\' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
    New-Item -ItemType Directory -Path $backup | Out-Null
    foreach ($file in $existing) { Copy-Item -LiteralPath $file -Destination $backup }
    Write-Output "之前的启动入口已备份到 $backup"
}
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = '-I -B "' + $root + '"'
$shortcut.Description = $description
$shortcut.WorkingDirectory = $root
$shortcut.IconLocation = "$env:SystemRoot\System32\shell32.dll,19"
$shortcut.Save()
Copy-Item -LiteralPath $link -Destination $menu -Force
Copy-Item -LiteralPath $template -Destination $command -Force
Write-Output "桌面入口 $menu"
Write-Output "命令入口 $command"
if (($env:Path -split ';') -notcontains $BinDir) {
    Write-Warning "$BinDir 不在当前 PATH 中。可双击桌面快捷方式，或运行命令文件的完整路径。"
}
