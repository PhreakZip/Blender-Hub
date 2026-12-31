#!/bin/bash
# Blender Hub installer for macOS (wrapper around install.py, which does the work; install.ps1 is the one for Windows).
#
#   bash install.sh --claude-desktop --test
#   bash install.sh --claude-code
#   bash install.sh --app                        # only the app: Blender Hub in ~/Applications
#   bash install.sh --claude-desktop --no-app    # without the app: a Blender window per session
#   bash install.sh --check
#   bash install.sh --claude-desktop --uninstall
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" || exit 1

# Python 3.9+: Homebrew's, then the one from python.org, then the one of this terminal, then Apple's.
for python in /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3 "$(command -v python3)" /usr/bin/python3; do
  [ -n "$python" ] && [ -x "$python" ] || continue
  # without the Command Line Tools this one only opens a window that offers to install them
  if [ "$python" = /usr/bin/python3 ] && ! xcode-select -p >/dev/null 2>&1; then continue; fi
  if "$python" -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
    exec "$python" "$here/install.py" "$@"
  fi
done
echo "[FAIL] Python 3.9+ not found. Install it with 'xcode-select --install', 'brew install python' or from https://www.python.org/downloads/"
exit 1
