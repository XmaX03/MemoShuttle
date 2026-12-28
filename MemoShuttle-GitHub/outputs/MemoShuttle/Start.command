#!/bin/zsh
set -eu
cd "$(dirname "$0")"
export PATH="/Library/Frameworks/Python.framework/Versions/3.14/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
exec ../../work/venv/bin/python3 -u check_server.py
