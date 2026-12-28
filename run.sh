#!/bin/sh
# Run PrintFrame from this folder without installing it: ./run.sh some.pdf
set -e
here="$(cd "$(dirname "$0")" && pwd)"
if [ ! -x "$here/.venv/bin/python" ]; then
    python3 -m venv --system-site-packages "$here/.venv"
    "$here/.venv/bin/python" -m pip install PySide6 PyMuPDF pycups
fi
PYTHONPATH="$here${PYTHONPATH:+:$PYTHONPATH}" exec "$here/.venv/bin/python" -m printframe "$@"
