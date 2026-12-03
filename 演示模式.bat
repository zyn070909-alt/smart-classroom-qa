@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo 请先运行 安装依赖.bat，或使用已安装的 Python 运行 python main.py --demo
  pause
  exit /b 1
)
.venv\Scripts\python.exe main.py --demo
pause
