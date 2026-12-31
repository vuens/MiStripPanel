# 一键打包：出 dist exe 与 release\MiStripPanel-<ver>-win64\，可选压 zip 并扫隐私串。
#   .\build.ps1        只打包
#   .\build.ps1 -Zip   顺带压 MiStripPanel-<ver>-win64.zip 并解包扫隐私串
param([switch]$Zip)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

# ---- 1. 版本只认 Cargo.toml ----
$toml = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'Cargo.toml') -Raw -Encoding UTF8
$m = [regex]::Match($toml, '(?m)^\s*version\s*=\s*"([0-9][0-9\.]*)"')
if (-not $m.Success) { throw 'Cargo.toml 里没找到 package.version' }
$ver = $m.Groups[1].Value
"build: version=$ver"

# ---- 2. 编 release ----
$running = @(Get-Process MiStripPanel -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith($PSScriptRoot, 'OrdinalIgnoreCase') })
if ($running.Count -gt 0) {
    "先结束正在跑的 Rust 版进程：$($running.Id -join ',')"
    $running | Stop-Process -Force
    Start-Sleep -Milliseconds 800
}
cargo build --release
if ($LASTEXITCODE -ne 0) { throw "cargo build --release 失败 code=$LASTEXITCODE" }

$exe = Join-Path $PSScriptRoot 'target\release\MiStripPanel.exe'
if (-not (Test-Path -LiteralPath $exe)) { throw "没找到 $exe" }
$fi = Get-Item -LiteralPath $exe
"exe: $($fi.Length) bytes, FileVersion=$($fi.VersionInfo.FileVersion), ProductVersion=$($fi.VersionInfo.ProductVersion)"

# ---- 2.5 抹掉 tauri 嵌进二进制的构建机绝对路径 ----
# tauri-build 会把 frontendDist 的绝对路径写进二进制（__TAURI_IIFE__ 那段后面），
# rustc 的 --remap-path-prefix 管不到这种字符串字面量，这里按字节等长填掉，不改结构。
$abs = $PSScriptRoot.TrimEnd('\')
$needle = [System.Text.Encoding]::UTF8.GetBytes($abs)
if ($needle.Length -gt 1) {
    $data = [System.IO.File]::ReadAllBytes($exe)
    $fill = [System.Text.Encoding]::UTF8.GetBytes(('.' * $abs.Length))
    $hits = 0
    for ($i = 0; $i -le $data.Length - $needle.Length; $i++) {
        if ($data[$i] -ne $needle[0]) { continue }
        $same = $true
        for ($j = 1; $j -lt $needle.Length; $j++) {
            if ($data[$i + $j] -ne $needle[$j]) { $same = $false; break }
        }
        if ($same) {
            [Array]::Copy($fill, 0, $data, $i, $fill.Length)
            $hits++
            $i += $needle.Length - 1
        }
    }
    if ($hits -gt 0) {
        [System.IO.File]::WriteAllBytes($exe, $data)
        "patched: 抹掉 $hits 处构建机路径（等长占位）"
    } else {
        "patched: 二进制里没有构建机路径"
    }
}

# ---- 3. 拼发布目录 release\MiStripPanel-<ver>-win64 ----
$rel = Join-Path $PSScriptRoot "release\MiStripPanel-$ver-win64"
if (Test-Path -LiteralPath $rel) { Remove-Item -LiteralPath $rel -Recurse -Force }
New-Item -ItemType Directory -Force -Path $rel | Out-Null
Copy-Item -LiteralPath $exe -Destination (Join-Path $rel 'MiStripPanel.exe') -Force

# 使用说明：项目根模板，首行版本行按实际版本改写
$tpl = Join-Path $PSScriptRoot '使用说明.txt'
if (Test-Path -LiteralPath $tpl) {
    $lines = @(Get-Content -LiteralPath $tpl -Encoding UTF8)
    if ($lines.Count -gt 0) { $lines[0] = "显示器电源面板 $ver  使用说明" }
    $lines | Out-File -LiteralPath (Join-Path $rel '使用说明.txt') -Encoding utf8NoBOM
}
# 包里绝不放 config.json / cloud_cache.json / service.log / .service_pause
"release: $rel"

# ---- 4. 压 zip + 扫隐私串 ----
if ($Zip) {
    $zipPath = Join-Path $PSScriptRoot ("MiStripPanel-$ver-win64.zip")
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    Compress-Archive -Path (Join-Path $rel '*') -DestinationPath $zipPath -CompressionLevel Optimal
    "zip: $zipPath $((Get-Item -LiteralPath $zipPath).Length) bytes"

    $scan = Join-Path $PSScriptRoot '_unzip_scan'
    if (Test-Path -LiteralPath $scan) { Remove-Item -LiteralPath $scan -Recurse -Force }
    Expand-Archive -LiteralPath $zipPath -DestinationPath $scan -Force

    # 本机路径与凭据不许出现在产物里（passToken 只在说明里作为名词出现，不算）
    $bad = Get-ChildItem -LiteralPath $scan -Recurse -File |
        Select-String -Pattern 'MR-K|2264021207|2055465773|Green_Softs|D:\\My\\Desktop|Doubao|C:\\Users' -List
    if ($bad) {
        "!!! 隐私串命中:"
        $bad | ForEach-Object { "  $($_.Path):$($_.LineNumber)" }
    } else {
        "privacy scan: clean"
    }
    foreach ($forbid in 'config.json', 'cloud_cache.json', 'service.log', '.service_pause') {
        if (Test-Path -LiteralPath (Join-Path $scan $forbid)) { "!!! 包里带了 $forbid" }
    }
    Remove-Item -LiteralPath $scan -Recurse -Force
}
