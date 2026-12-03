#!/bin/bash
source "$(cd "$(dirname "$0")" && pwd)/mac_launcher.sh"
run_existing main.py --demo
pause_terminal
