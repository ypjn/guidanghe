[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ZipPath,
    [Parameter(Mandatory = $true)][string]$EvidenceDir,
    [string]$ExtractRoot = ""
)

$ErrorActionPreference = "Stop"
$ZipPath = (Resolve-Path -LiteralPath $ZipPath).Path
if (-not $ExtractRoot) {
    $PackDir = Split-Path -Parent $MyInvocation.MyCommand.Path
    $RepoRoot = Split-Path -Parent $PackDir
    $ExtractRoot = Join-Path $RepoRoot (".tmp\windows-accept-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
}
New-Item -ItemType Directory -Force -Path $EvidenceDir | Out-Null
$EvidenceDir = (Resolve-Path -LiteralPath $EvidenceDir).Path
New-Item -ItemType Directory -Force -Path $ExtractRoot | Out-Null
$ExtractRoot = [System.IO.Path]::GetFullPath($ExtractRoot)

Write-Host "extract: $ExtractRoot"
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::ExtractToDirectory($ZipPath, $ExtractRoot)
$AppRoot = Get-ChildItem -LiteralPath $ExtractRoot -Directory | Where-Object {
    Test-Path -LiteralPath (Join-Path $_.FullName "app\main.py")
} | Select-Object -First 1
if (-not $AppRoot) { throw "app\main.py not found after extract" }
$Root = $AppRoot.FullName

$Report = [ordered]@{
    zip = $ZipPath
    extract_root = $ExtractRoot
    app_root = $Root
    checks = @()
}

function Add-Check([string]$Name, [bool]$Ok, [string]$Detail) {
    $script:Report.checks += [ordered]@{ name = $Name; ok = $Ok; detail = $Detail }
    if (-not $Ok) { throw "FAIL: $Name -- $Detail" }
    Write-Host "[OK] $Name : $Detail"
}

$Exe = Join-Path $Root "归档盒.exe"
$RuntimePyw = Join-Path $Root "runtime\pythonw.exe"
$RuntimePy = Join-Path $Root "runtime\python.exe"
$Identity = Join-Path $Root "app\build_identity.json"
Add-Check "exe" (Test-Path -LiteralPath $Exe) $Exe
Add-Check "runtime_pythonw" (Test-Path -LiteralPath $RuntimePyw) $RuntimePyw
Add-Check "identity" (Test-Path -LiteralPath $Identity) $Identity

$IdentityObj = Get-Content -LiteralPath $Identity -Raw -Encoding UTF8 | ConvertFrom-Json
$Report.version = $IdentityObj.version
$Report.commit = $IdentityObj.commit
Add-Check "commit_not_unknown" ($IdentityObj.commit -and $IdentityObj.commit -ne "unknown") $IdentityObj.commit

$env:PYTHONPATH = $null
$env:ARCHIVEBOX_BUILD_PYTHON = $null
$env:ARCHIVEBOX_APP_DIR = $null
$env:ARCHIVEBOX_LOG_DIR = $null
$env:ARCHIVEBOX_INDEX_DB = $null
$env:QT_QPA_PLATFORM = $null
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

function Get-TreeFingerprint([string]$Path) {
    $files = Get-ChildItem -LiteralPath $Path -Recurse -File | Sort-Object FullName
    $lines = foreach ($f in $files) {
        $rel = $f.FullName.Substring($Path.Length).TrimStart("\").Replace("\", "/")
        "{0}|{1}" -f $rel, $f.Length
    }
    $text = ($lines -join "`n")
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($text)
    $h = [System.Security.Cryptography.SHA256]::Create()
    return ([BitConverter]::ToString($h.ComputeHash($bytes)) -replace "-", "").ToLower()
}

$Before = Get-TreeFingerprint $Root
$Report.fingerprint_before = $Before
$Report.file_count_before = (Get-ChildItem -LiteralPath $Root -Recurse -File).Count

$LibInit = Join-Path $Root "资料库\__init__.py"
Add-Check "library_present" (Test-Path -LiteralPath $LibInit) $LibInit

$SmokePy = @"
import json, os, sys, tempfile
root = r'''$Root'''
sys.path.insert(0, root)
sys.path.insert(0, os.path.join(root, 'app'))
os.environ['ARCHIVEBOX_APP_DIR'] = tempfile.mkdtemp(prefix='archivebox_accept_')
os.environ['ARCHIVEBOX_LOG_DIR'] = os.environ['ARCHIVEBOX_APP_DIR']
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import archivebox_dllpath
import backup_dialog, backup_service, volume_identity, main
import 资料库
from app_metadata import APP_VERSION
print(json.dumps({'imports_ok': True, 'library_ok': True, 'version': APP_VERSION}, ensure_ascii=False))
"@
$SmokeFile = Join-Path $EvidenceDir "smoke_imports.py"
Set-Content -Encoding UTF8 -LiteralPath $SmokeFile -Value $SmokePy
& $RuntimePy $SmokeFile
Add-Check "smoke_imports" ($LASTEXITCODE -eq 0) "exit=$LASTEXITCODE"

& $RuntimePy -m 资料库.directory --help | Out-Null
Add-Check "library_directory_help" ($LASTEXITCODE -eq 0) "exit=$LASTEXITCODE"

# 与 归档盒源码/product_acceptance.py 的 PACKAGED_ACCEPTANCE 顺序一致。
# reopen-undo 复用 organize 的工作目录；upgrade-check 复用 upgrade-seed 的目录和用户数据。
$AcceptanceCommands = @(
    "imports",
    "organize",
    "reopen-undo",
    "learning-agent",
    "backup-roundtrip",
    "upgrade-seed",
    "upgrade-check",
    "smoke-gui"
)
$AcceptanceWork = @{
    "imports" = "imports"
    "organize" = "organize"
    "reopen-undo" = "organize"
    "learning-agent" = "learning"
    "backup-roundtrip" = "backup"
    "upgrade-seed" = "upgrade"
    "upgrade-check" = "upgrade"
    "smoke-gui" = "smoke"
}
$AcceptWork = Join-Path $EvidenceDir "accept-workdir"
New-Item -ItemType Directory -Force -Path $AcceptWork | Out-Null
$CurrentExe = $Exe
foreach ($Command in $AcceptanceCommands) {
    if ($Command -eq "upgrade-seed") {
        $env:ARCHIVEBOX_APP_DIR = Join-Path $AcceptWork "upgrade-appdata"
        $env:ARCHIVEBOX_LOG_DIR = Join-Path $AcceptWork "upgrade-logs"
        New-Item -ItemType Directory -Force -Path $env:ARCHIVEBOX_APP_DIR, $env:ARCHIVEBOX_LOG_DIR | Out-Null
    }
    if ($Command -eq "upgrade-check") {
        $CopyRoot = Join-Path $ExtractRoot ("replaced-app-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
        Copy-Item -LiteralPath $Root -Destination $CopyRoot -Recurse -Force
        $CurrentExe = Join-Path $CopyRoot "归档盒.exe"
    }
    if ($Command -eq "smoke-gui") {
        $CurrentExe = $Exe
        $env:QT_QPA_PLATFORM = "offscreen"
    } else {
        Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
    }
    $WorkDir = Join-Path $AcceptWork $AcceptanceWork[$Command]
    New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
    # 用调用运算符直接跑：受限/无交互会话里 Start-Process 可能被 UAC 取消，
    # 而 & 继承当前控制台并可靠拿到退出码。
    Push-Location (Split-Path $CurrentExe -Parent)
    try {
        & $CurrentExe --product-acceptance $Command $WorkDir
        $Code = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    if ($null -eq $Code) { $Code = -1 }
    Add-Check "${Command}_exit" ($Code -eq 0) "exit=$Code exe=$CurrentExe"
}

$After = Get-TreeFingerprint $Root
$Report.fingerprint_after = $After
Add-Check "package_unchanged" ($Before -eq $After) "before=$Before after=$After"

$Bad = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object {
    $_.Name -match "credentials|secrets|\.env$" -or
    $_.FullName -match "\\.venv\\" -or
    (
        # 只拒绝我们自己的 tests/。完整包的第三方库（certifi、colorama 等）自带 tests，不算产品测试。
        $_.FullName -match "\\tests\\" -and
        $_.FullName -notmatch "\\runtime\\Lib\\site-packages\\"
    )
})
Add-Check "no_private_or_tests" ($Bad.Count -eq 0) ("count=" + $Bad.Count)

$LogInPackage = Test-Path -LiteralPath (Join-Path $Root "启动日志.txt")
Add-Check "no_log_in_package" (-not $LogInPackage) "startup_log_in_package=$LogInPackage"

$OutJson = Join-Path $EvidenceDir "accept_windows_report.json"
($Report | ConvertTo-Json -Depth 6) | Set-Content -Encoding UTF8 -LiteralPath $OutJson
Write-Host "report=$OutJson"
Write-Host "ACCEPT_OK"
exit 0