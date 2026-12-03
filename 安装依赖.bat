@echo off
chcp 65001 >nul
cd /d "%~dp0"
py -3.11 setup_env.py
if errorlevel 1 goto failed
echo 安装完成，请运行 启动.bat
pause
exit /b 0
:failed
echo 安装未完成。请确认安装了64位 Python 3.11，并检查网络与终端错误。
pause
exit /b 1
