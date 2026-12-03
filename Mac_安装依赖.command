#!/bin/bash
source "$(cd "$(dirname "$0")" && pwd)/mac_launcher.sh"
if find_python311; then
    "$PROJECT_PYTHON" setup_env.py
fi
pause_terminal
