# 生成独立的本地 Windows 便携目录，排除截图、日志与诊断数据库。
param([switch]$CodeOnly)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$out = Join-Path $PWD "dist/QuestPanel"
New-Item -ItemType Directory -Path "$out/runtime/packages","$out/questpanel" -Force | Out-Null
if (!$CodeOnly) {
foreach ($name in "python","platform-tools","scrcpy") {
    if (Test-Path "runtime/$name") {
        Copy-Item "runtime/$name" "$out/runtime/" -Recurse -Force
    }
}
foreach ($pkg in "PySide6","shiboken6") {
    Copy-Item "venv/Lib/site-packages/$pkg" "$out/runtime/packages/" -Recurse -Force
}
}
# 按后缀选取源码与资源，避免把用户数据放进软件。
Get-ChildItem questpanel -Recurse -File | Where-Object { $_.Extension -in ".py",".qss",".svg" -and $_.Name -ne "_tmp_test_boot.py" } | ForEach-Object {
    $dest = Join-Path $out (Resolve-Path -Relative $_.FullName)
    New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
    Copy-Item -LiteralPath $_.FullName -Destination $dest -Force
}
& "$env:WINDIR/Microsoft.NET/Framework64/v4.0.30319/csc.exe" /nologo /codepage:65001 /target:winexe "/out:$out/QuestPanel.exe" "$PSScriptRoot\Launcher.cs"
if ($LASTEXITCODE) {throw "入口编译失败"}
Write-Output "$out/QuestPanel.exe"
