# Assemble Windows portable package: runtime + app + ArchiveBox.exe
# Layout matches Go launcher: runtime\pythonw.exe , app\main.py

[CmdletBinding()]
param(
    [string]$PythonExe = $env:ARCHIVEBOX_BUILD_PYTHON,
    [string]$GoExe = $env:ARCHIVEBOX_BUILD_GO,
    [string]$EmbedPythonZip = $env:ARCHIVEBOX_EMBED_PYTHON_ZIP,
    [switch]$AllowUnknownCommit,
    [switch]$AllowSourceOnly,
    [ValidateSet("standard", "full")]
    [string]$Variant = "standard"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Pack = Join-Path $Root "打包"
$Src = Join-Path $Root "归档盒源码"
$Dist = Join-Path $Pack "dist"
$Tools = Join-Path $Pack "_tools"

function Assert-ExitCode {
    param([string]$Label, [int]$Code)
    if ($Code -ne 0) {
        throw "$Label failed, exit=$Code"
    }
}

function Invoke-Native {
    param([string]$Label, [string]$FilePath, [Parameter(ValueFromRemainingArguments=$true)][string[]]$ArgumentList)
    Write-Host ">> $Label"
    & $FilePath @ArgumentList
    Assert-ExitCode $Label $LASTEXITCODE
}

function Copy-SourceTree {
    param(
        [string]$Source,
        [string]$Destination,
        [string[]]$SkipNames
    )
    $CacheDirs = @("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv")
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    Get-ChildItem -LiteralPath $Source -Force -ErrorAction SilentlyContinue | ForEach-Object {
        if ($_.PSIsContainer) {
            if ($CacheDirs -contains $_.Name) { return }
            # 历史测试落在源码树里的 0700 目录，换会话后无法读取，不能挡住打包。
            if ($_.Name -like "archivebox_*") { return }
            Copy-SourceTree -Source $_.FullName -Destination (Join-Path $Destination $_.Name) -SkipNames $SkipNames
            return
        }
        if ($SkipNames -contains $_.Name) { return }
        if ($_.Extension -in @(".pyc", ".pyo")) { return }
        Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $Destination $_.Name) -Force
    }
}

if (-not $PythonExe) {
    $candidate = Join-Path $Root ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $candidate) { $PythonExe = $candidate }
}
if (-not $PythonExe -or -not (Test-Path -LiteralPath $PythonExe)) {
    throw "Pass -PythonExe or ARCHIVEBOX_BUILD_PYTHON"
}
if (-not $GoExe) {
    $candidate = Join-Path $Tools "go\bin\go.exe"
    if (Test-Path -LiteralPath $candidate) { $GoExe = $candidate }
}
if (-not $EmbedPythonZip) {
    $candidate = Get-ChildItem -LiteralPath $Tools -Filter "python-*-embed-amd64.zip" -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending | Select-Object -First 1
    if ($candidate) { $EmbedPythonZip = $candidate.FullName }
}

Write-Host "Python: $PythonExe"
Invoke-Native "check-deps" $PythonExe "-c" "import PySide6, pypdf; print('deps-ok')"

$Commit = (& git -C $Root rev-parse HEAD 2>$null)
if (-not $Commit) { $Commit = "unknown" }
if ($Commit -eq "unknown" -and -not $AllowUnknownCommit) {
    throw "Cannot resolve git commit; refuse release build (use -AllowUnknownCommit to override)"
}
$Dirty = (& git -C $Root status --porcelain)
if ($Dirty) {
    throw "工作区还有未提交改动，不能把当前 HEAD 写成这只成品包的构建提交。"
}
& $PythonExe (Join-Path $Pack "check_release.py") "--strict"
Assert-ExitCode "check-release" $LASTEXITCODE
$Version = & $PythonExe -c "import sys; sys.path.insert(0, r'$Src'); from app_metadata import APP_VERSION; print(APP_VERSION)"
Assert-ExitCode "read-version" $LASTEXITCODE
$Version = ($Version | Select-Object -Last 1).ToString().Trim()
if (-not $Version) { throw "empty version" }

$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$DraftLeaf = "windows-build-$Stamp"
if ($Commit -and $Commit -ne "unknown") {
    $DraftLeaf = "windows-build-" + $Commit.Substring(0, [int][Math]::Min(12, $Commit.Length)) + "-$Stamp"
}
$Draft = Join-Path (Join-Path $Root ".tmp") $DraftLeaf
if (Test-Path -LiteralPath $Draft) {
    throw "草稿目录已存在，停止以免覆盖：$Draft"
}
New-Item -ItemType Directory -Path $Draft | Out-Null
$OutDir = Join-Path $Draft "归档盒-windows"
New-Item -ItemType Directory -Path $OutDir | Out-Null
$AppDir = Join-Path $OutDir "app"
New-Item -ItemType Directory -Path $AppDir | Out-Null

$SkipDirs = @("tests", "__pycache__", ".venv", ".git", ".archivebox-backup", ".organizer", "dist", "build", "evidence")
$SkipNames = @(".env", "credentials.json", "secrets.json", "Thumbs.db", ".DS_Store")
Get-ChildItem -LiteralPath $Src -File | Where-Object {
    $_.Extension -in ".py", ".txt", ".png", ".json", ".md" -and $_.Name -notin $SkipNames
} | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $AppDir $_.Name) -Force
}
$Handbook = Join-Path (Split-Path $Src -Parent) "docs\handbooks\2026-11-23-classification-handbook.md"
if (Test-Path -LiteralPath $Handbook) {
    $HandbookDir = Join-Path $AppDir "handbooks"
    New-Item -ItemType Directory -Path $HandbookDir -Force | Out-Null
    Copy-Item -LiteralPath $Handbook -Destination (Join-Path $HandbookDir "2026-11-23-classification-handbook.md") -Force
}
Get-ChildItem -LiteralPath $Src -Directory | Where-Object { $_.Name -notin $SkipDirs } | ForEach-Object {
    Copy-SourceTree -Source $_.FullName -Destination (Join-Path $AppDir $_.Name) -SkipNames $SkipNames
}

$LibSrc = Join-Path $Root "资料库"
if (-not (Test-Path -LiteralPath $LibSrc)) { throw "missing $LibSrc" }
$LibDest = Join-Path $OutDir "资料库"
New-Item -ItemType Directory -Path $LibDest | Out-Null
Get-ChildItem -LiteralPath $LibSrc -File | Where-Object {
    $_.Extension -in ".py", ".txt", ".md" -and $_.Name -notin $SkipNames
} | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $LibDest $_.Name) -Force
}
Get-ChildItem -LiteralPath $LibSrc -Directory | Where-Object { $_.Name -notin $SkipDirs } | ForEach-Object {
    Copy-SourceTree -Source $_.FullName -Destination (Join-Path $LibDest $_.Name) -SkipNames $SkipNames
}

if ($Variant -eq "full") {
    $ReqName = "requirements-windows-full.txt"
    $Channel = "windows-x64-full"
    $ZipSuffix = "-full"
    $PackageNote = "这个完整包包含文件夹监视、扫描版 PDF 渲染、RapidOCR 和 Windows 系统文字识别。监视和识别默认都关闭。"
} else {
    $ReqName = "requirements-windows-portable.txt"
    $Channel = "windows-x64"
    $ZipSuffix = ""
    $PackageNote = "这个标准包能提取 PDF 里可复制的文字。文件夹监视、扫描版 PDF 渲染和 RapidOCR 没有打进这个包；缺少组件时对应功能保持关闭。"
}
$Req = Join-Path $Pack $ReqName
if (-not (Test-Path -LiteralPath $Req)) { throw "missing $Req" }

$DllHelper = Join-Path $Pack "win-launcher\archivebox_dllpath.py"
if (Test-Path -LiteralPath $DllHelper) {
    Copy-Item -LiteralPath $DllHelper -Destination (Join-Path $AppDir "archivebox_dllpath.py") -Force
}

$Identity = Join-Path $AppDir "build_identity.json"
$IdentityPy = @"
import sys
sys.path.insert(0, r'$Src')
from app_metadata import write_build_identity
write_build_identity(r'$Identity', r'$Commit', r'$Channel')
"@
$IdentityScript = Join-Path $Draft "_write_identity.py"
Set-Content -LiteralPath $IdentityScript -Value $IdentityPy -Encoding UTF8
Invoke-Native "write-identity" $PythonExe $IdentityScript

if (-not $AllowSourceOnly) {
    if (-not $EmbedPythonZip -or -not (Test-Path -LiteralPath $EmbedPythonZip)) {
        throw "missing embed python zip (-EmbedPythonZip)"
    }
    if (-not $GoExe -or -not (Test-Path -LiteralPath $GoExe)) {
        throw "missing go (-GoExe); required for ArchiveBox.exe"
    }

    $RuntimeDir = Join-Path $OutDir "runtime"
    New-Item -ItemType Directory -Path $RuntimeDir | Out-Null
    Expand-Archive -LiteralPath $EmbedPythonZip -DestinationPath $RuntimeDir -Force
    $EmbedPy = Join-Path $RuntimeDir "python.exe"
    $EmbedPyw = Join-Path $RuntimeDir "pythonw.exe"
    if (-not (Test-Path -LiteralPath $EmbedPy)) { throw "embed zip missing python.exe" }
    if (-not (Test-Path -LiteralPath $EmbedPyw)) { throw "embed zip missing pythonw.exe" }

    $Pth = Get-ChildItem -LiteralPath $RuntimeDir -Filter "python*._pth" | Select-Object -First 1
    if (-not $Pth) { throw "embed zip missing python*._pth" }
    $zipName = $Pth.Name -replace "\._pth$", ".zip"
    @(
        $zipName
        "."
        "Lib\site-packages"
        "..\app"
        ".."
        "import site"
    ) | Set-Content -Encoding ASCII -LiteralPath $Pth.FullName

    $Site = Join-Path $RuntimeDir "Lib\site-packages"
    New-Item -ItemType Directory -Path $Site -Force | Out-Null
    Invoke-Native "pip-target-install" $PythonExe "-m" "pip" "install" "--upgrade" "--target" $Site "-r" $Req

    $QWindows = Get-ChildItem -LiteralPath $Site -Recurse -Filter "qwindows.dll" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $QWindows) { throw "qwindows.dll missing after PySide6 install" }

    $LauncherDir = Join-Path $Pack "win-launcher"
    if (-not (Test-Path -LiteralPath (Join-Path $LauncherDir "main.go"))) { throw "missing win-launcher/main.go" }
    Write-Host "build launcher: $GoExe"
    $env:CGO_ENABLED = "0"
    $env:GOTMPDIR = Join-Path $Tools "gotmp"
    $env:GOCACHE = Join-Path $Tools "gocache"
    $env:GOPATH = Join-Path $Tools "gopath"
    $env:GOMODCACHE = Join-Path $Tools "gomodcache"
    foreach ($d in @($env:GOTMPDIR, $env:GOCACHE, $env:GOPATH, $env:GOMODCACHE)) {
        New-Item -ItemType Directory -Force -Path $d | Out-Null
    }
    Push-Location -LiteralPath $LauncherDir
    try {
        & $GoExe build -o (Join-Path $OutDir "归档盒.exe") .
        Assert-ExitCode "go-build" $LASTEXITCODE
    } finally {
        Pop-Location
    }
    if (-not (Test-Path -LiteralPath (Join-Path $OutDir "归档盒.exe"))) { throw "归档盒.exe not produced" }

    @(
        "@echo off"
        "setlocal"
        "set ROOT=%~dp0"
        '"%ROOT%runtime\python.exe" "%ROOT%app\main.py" %*'
        "exit /b %ERRORLEVEL%"
    ) | Set-Content -Encoding ASCII -LiteralPath (Join-Path $OutDir "启动归档盒.bat")
} else {
    Write-Host "AllowSourceOnly: source package without runtime"
    Copy-Item -LiteralPath $Req -Destination (Join-Path $OutDir "requirements-windows-portable.txt")
    @(
        "@echo off"
        "setlocal"
        "set ROOT=%~dp0"
        "set PYTHONPATH=%ROOT%;%ROOT%app"
        'python "%ROOT%app\main.py" %*'
        "exit /b %ERRORLEVEL%"
    ) | Set-Content -Encoding ASCII -LiteralPath (Join-Path $OutDir "启动归档盒.bat")
}

$Readme = @"
归档盒 Windows 免安装版（V$Version）
形态：$Variant
构建提交：$Commit

请把整个文件夹一起拷走，不要只拷「归档盒.exe」。
双击「归档盒.exe」打开，不需要安装 Python。解压后再打开。

整理记录在 %APPDATA%\归档盒，启动日志在 %LOCALAPPDATA%\归档盒。

$PackageNote
"@
Set-Content -Encoding UTF8 -LiteralPath (Join-Path $OutDir "使用说明.txt") -Value $Readme

$ZipName = "归档盒-$Version-windows-x64$ZipSuffix.zip"
$ZipPath = Join-Path $Dist $ZipName
if (Test-Path -LiteralPath $ZipPath) {
    $Suffix = $Stamp
    if ($Commit -and $Commit -ne "unknown") {
        $Suffix = $Commit.Substring(0, [int][Math]::Min(12, $Commit.Length))
    }
    $ZipName = "归档盒-$Version-$Suffix-windows-x64.zip"
    $ZipPath = Join-Path $Dist $ZipName
}
if (Test-Path -LiteralPath $ZipPath) {
    $ZipName = "归档盒-$Version-$Stamp-windows-x64.zip"
    $ZipPath = Join-Path $Dist $ZipName
}
if (Test-Path -LiteralPath $ZipPath) {
    throw "正式输出已有同名候选包，停止以免覆盖：$ZipPath"
}
New-Item -ItemType Directory -Force -Path $Dist | Out-Null
# PowerShell 5.1 的 Compress-Archive 对几百 MB 的草稿会一直停在 0 字节。
Invoke-Native "zip-unicode" $PythonExe (Join-Path $Pack "zip_unicode.py") $OutDir $ZipPath
$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $ZipPath).Hash.ToLower()
# 中文文件名必须按 UTF-8 写入；ASCII 会把文件名变成 ???（无 BOM，追加到已有清单）
$SumsPath = Join-Path $Dist "SHA256SUMS-windows.txt"
$SumsPrefix = ""
# 已有清单若末尾缺少换行，先补一个，避免新行接在旧行后面
if ((Test-Path -LiteralPath $SumsPath) -and (Get-Item -LiteralPath $SumsPath).Length -gt 0) {
    $SumsBytes = [IO.File]::ReadAllBytes($SumsPath)
    if ($SumsBytes[-1] -ne 10) { $SumsPrefix = "`r`n" }
}
[IO.File]::AppendAllText($SumsPath, "$SumsPrefix$hash  $ZipName`r`n", (New-Object System.Text.UTF8Encoding($false)))

Write-Host "OUT=$OutDir"
Write-Host "ZIP=$ZipPath"
Write-Host "SHA256=$hash"
Write-Host "COMMIT=$Commit"
Write-Host "VERSION=$Version"
