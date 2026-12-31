# 一键打包。版本号只认 panel.py 里的 APP_VERSION。
#   .\build.ps1        打包到 dist\ 和 release\MiStripPanel-<ver>-win64\
#   .\build.ps1 -Zip   再压出 MiStripPanel-<ver>-win64.zip，并解包做一次隐私自检
param([switch]$Zip)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$proj = $PSScriptRoot

# ---- 1. 从源码读版本 ----
$text = Get-Content -LiteralPath (Join-Path $proj 'panel.py') -Raw -Encoding UTF8
$m = [regex]::Match($text, 'APP_VERSION\s*=\s*"([0-9][0-9\.]*)"')
if (-not $m.Success) { throw 'panel.py 里没找到 APP_VERSION' }
$ver = $m.Groups[1].Value
$dm = [regex]::Match($text, 'APP_DATE\s*=\s*"([^"]+)"')
$date = if ($dm.Success) { $dm.Groups[1].Value } else { Get-Date -Format 'yyyy-MM-dd' }
$parts = @($ver.Split('.') | ForEach-Object { [int]$_ })
while ($parts.Count -lt 4) { $parts += 0 }
$v4 = ($parts[0..3] -join ',')
"build: version=$ver date=$date"

# ---- 2. exe 版本资源（右键属性里能看到版本号）----
$vi = @"
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=($v4), prodvers=($v4),
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0,0)
  ),
  kids=[
    StringFileInfo([
      StringTable('080404B0', [
        StringStruct('CompanyName', 'MiStripPanel'),
        StringStruct('FileDescription', 'MiStripPanel 显示器电源面板'),
        StringStruct('FileVersion', '$ver'),
        StringStruct('InternalName', 'MiStripPanel'),
        StringStruct('OriginalFilename', 'MiStripPanel.exe'),
        StringStruct('ProductName', '显示器电源面板'),
        StringStruct('ProductVersion', '$ver')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"@
[System.IO.File]::WriteAllText((Join-Path $proj 'version_info.txt'), $vi, (New-Object System.Text.UTF8Encoding $false))

# ---- 3. 打包 ----
& (Join-Path $proj '.venv\Scripts\python.exe') -m PyInstaller --noconfirm --onefile --noconsole `
    --name MiStripPanel --icon app.ico --add-data "app.ico;." --add-data "app_icon_256.png;." `
    --hidden-import cloud --hidden-import service --hidden-import micloud --hidden-import micloud.miutils `
    --version-file version_info.txt panel.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败 code=$LASTEXITCODE" }

$exe = Join-Path $proj 'dist\MiStripPanel.exe'
$fi = Get-Item -LiteralPath $exe
"exe: $($fi.Length) bytes, FileVersion=$($fi.VersionInfo.FileVersion)"

# ---- 4. 发布目录 ----
$rel = Join-Path $proj "release\MiStripPanel-$ver-win64"
New-Item -ItemType Directory -Force -Path $rel | Out-Null
Copy-Item -LiteralPath $exe -Destination (Join-Path $rel 'MiStripPanel.exe') -Force
$readme = Join-Path $rel '使用说明.txt'
$lines = @(Get-Content -LiteralPath (Join-Path $proj '使用说明.txt') -Encoding UTF8)
$lines[0] = "显示器电源面板 $ver  使用说明"
$lines | Out-File -LiteralPath $readme -Encoding utf8NoBOM
"release: $rel"

# ---- 5. 压 zip + 隐私自检 ----
if ($Zip) {
    $zipPath = Join-Path $proj ("MiStripPanel-$ver-win64.zip")
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    Compress-Archive -Path (Join-Path $rel '*') -DestinationPath $zipPath -CompressionLevel Optimal
    "zip: $zipPath $((Get-Item -LiteralPath $zipPath).Length) bytes"

    $scan = Join-Path $proj '_unzip_scan'
    if (Test-Path -LiteralPath $scan) { Remove-Item -LiteralPath $scan -Recurse -Force }
    Expand-Archive -LiteralPath $zipPath -DestinationPath $scan -Force
    # 只找真东西：本机用户目录、真实凭据值。passToken 这个词本身是说明里的正常名词。
    $bad = Get-ChildItem -LiteralPath $scan -Recurse -File |
        Select-String -Pattern 'C:\\Users\\[^"\\]+|/Users/[^/"\\]+|Green_Softs' -List
    if ($bad) { "!!! 命中本机路径:"; $bad | ForEach-Object { "  $($_.Path):$($_.LineNumber)" } }
    else { "privacy scan: clean" }
    if (Test-Path -LiteralPath (Join-Path $scan 'config.json')) { "!!! 包里带了 config.json" }
    Remove-Item -LiteralPath $scan -Recurse -Force
}
