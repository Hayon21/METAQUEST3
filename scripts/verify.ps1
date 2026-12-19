# 在当前工程环境中运行离线回归，不发布或上传任何文件。
param([switch]$Portable)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
$python = Join-Path $PWD 'runtime/python/tools/python.exe'
if (!(Test-Path $python)) { $python = Join-Path $PWD 'venv/Scripts/python.exe' }
$env:PYTHONPATH = "$PWD\questpanel;$PWD\venv\Lib\site-packages"
$env:QT_QPA_PLATFORM = 'offscreen'
& $python -B -m unittest discover -s tests
if ($LASTEXITCODE) { throw '测试未通过' }
& $python -B questpanel/main.py --self-check
if ($LASTEXITCODE) { throw '源码自检失败' }
if ($Portable) {
    $result = Start-Process -WindowStyle Hidden -FilePath 'dist/QuestPanel/QuestPanel.exe' -ArgumentList '--self-check' -PassThru -Wait
    if ($result.ExitCode -ne 0) { throw '便携版启动失败' }
    Write-Output 'QuestPanel.exe OK'
}
