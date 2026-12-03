#!/bin/bash
# Shared functions for Finder .command entrypoints. Do not install Python automatically.
set -u
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR" || exit 1

find_python311() {
    local candidate
    for candidate in /Library/Frameworks/Python.framework/Versions/3.11/bin/python3.11 /opt/homebrew/bin/python3.11 python3.11; do
        if "$candidate" -c 'import sys,platform; raise SystemExit(sys.version_info[:2] != (3,11) or platform.machine() not in ("arm64","aarch64"))' 2>/dev/null; then
            PROJECT_PYTHON="$candidate"
            return 0
        fi
    done
    echo '未找到原生arm64 Python 3.11。请先安装python.org的macOS universal2 Python 3.11。'
    echo '下载与安装说明见 README，勿通过Rosetta运行。'
    return 1
}

run_existing() {
    local selected_python
    if [ -x "$PROJECT_DIR/.venv/bin/python" ]; then
        selected_python="$PROJECT_DIR/.venv/bin/python"
    elif [ "${1:-}" = 'main.py' ] && [ "${2:-}" = '--demo' ]; then
        find_python311 || return 1
        selected_python="$PROJECT_PYTHON"
    else
        echo '请先运行 Mac_安装依赖.command。'
        return 1
    fi
    # Persist the successful certifi-based launch without changing VPN settings.
    # Keep any trusted CA bundle explicitly supplied by the user.
    local certificate_bundle
    if [ -z "${SSL_CERT_FILE:-}" ]; then
        certificate_bundle="$("$selected_python" -m certifi 2>/dev/null)" || certificate_bundle=''
        if [ -n "$certificate_bundle" ] && [ -f "$certificate_bundle" ]; then
            export SSL_CERT_FILE="$certificate_bundle"
        fi
    fi
    "$selected_python" "$@"
}

pause_terminal() {
    echo ''
    read -r -p '按回车关闭此窗口…' _project_reply || true
}
