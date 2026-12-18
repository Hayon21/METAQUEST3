@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
rem 优先使用随项目移动的解释器，避免旧虚拟环境绑定原电脑路径。
set "PYTHON=%~dp0runtime\python\tools\python.exe"
if not exist "%PYTHON%" set "PYTHON=%~dp0venv\Scripts\python.exe"
set "PYTHONPATH=%~dp0questpanel;%~dp0runtime\packages;%~dp0venv\Lib\site-packages"
set "PYTHONNOUSERSITE=1"
if not defined QUESTPANEL_ADB set "QUESTPANEL_ADB=%~dp0runtime\platform-tools\adb.exe"
rem 设备检测由主界面异步执行，未连接也能打开。
"%PYTHON%" -B "%~dp0questpanel\main.py" %*
if errorlevel 1 (
    echo 请检查 runtime 目录或重新创建 venv 并安装 questpanel\requirements.txt
    pause
    exit /b 1
)
