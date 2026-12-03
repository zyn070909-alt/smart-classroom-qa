#!/bin/bash
source "$(cd "$(dirname "$0")" && pwd)/mac_launcher.sh"
if [ -x "$PROJECT_DIR/.venv/bin/python" ]; then
    "$PROJECT_DIR/.venv/bin/python" check_environment.py
elif find_python311; then
    "$PROJECT_PYTHON" check_environment.py
fi
pause_terminal
