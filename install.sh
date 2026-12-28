#!/bin/sh
# Install PrintFrame for the current user (no root needed).
#   ./install.sh              install or update
#   ./install.sh --uninstall  remove it again
set -e
here="$(cd "$(dirname "$0")" && pwd)"
data="${XDG_DATA_HOME:-$HOME/.local/share}"
app="$data/printframe"
bin="$HOME/.local/bin/printframe"
desktop="$data/applications/printframe.desktop"
icon="$data/icons/hicolor/scalable/apps/printframe.svg"

refresh() {
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$data/applications" || true
    fi
}

if [ "$1" = "--uninstall" ]; then
    rm -rf "$app/venv"
    rmdir "$app" 2>/dev/null || true
    rm -f "$bin" "$desktop" "$icon"
    refresh
    echo "PrintFrame is removed."
    exit 0
fi

# Uses PySide6 and pycups from your distribution when they are installed.
python3 -m venv --system-site-packages "$app/venv"
"$app/venv/bin/python" -m pip install --upgrade "$here"

mkdir -p "$(dirname "$bin")" "$(dirname "$desktop")" "$(dirname "$icon")"
ln -sf "$app/venv/bin/printframe" "$bin"
cp "$here/printframe/data/printframe.svg" "$icon"
cat > "$desktop" <<END
[Desktop Entry]
Type=Application
Name=PrintFrame
Comment=View PDFs and print exactly the part you frame
Exec="$bin" %f
Icon=printframe
Terminal=false
Categories=Office;Viewer;
MimeType=application/pdf;
END
refresh
echo "Installed. Start it from the app menu or with: printframe file.pdf"
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo "Note: $HOME/.local/bin is not in your PATH." ;;
esac
