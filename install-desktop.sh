#!/usr/bin/env sh
# Install per-user shortcuts. No sudo or packages required.
set -eu
APP_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)"
python3 - "$APP_DIR" <<'PY'
import os
from pathlib import Path
import shutil
import subprocess
import sys

app = Path(sys.argv[1]) / "sony_gallery.py"
if not app.is_file():
    raise SystemExit("Cannot find sony_gallery.py next to this installer.")

# Desktop Entry Exec uses its own quoting rules, not shell evaluation.
def exec_argument(value):
    value = str(value)
    if "\n" in value or "\r" in value:
        raise SystemExit("Newlines in installation paths are not supported.")
    value = value.replace("%", "%%")
    for char in ("\\", '"', "$", "`"):
        value = value.replace(char, "\\" + char)
    return '"' + value.replace("\\", "\\\\") + '"'

entry = (
    "[Desktop Entry]\n"
    "Type=Application\n"
    "Name=Sony Media Picker\n"
    "Comment=Import camera media and back it up\n"
    "Exec=/usr/bin/env python3 " + exec_argument(app) + "\n"
    "Icon=camera-photo\n"
    "Terminal=true\n"
    "Categories=Graphics;Photography;\n"
    "StartupNotify=false\n"
    "X-SonyMediaPicker-Managed=true\n"
)

home = Path.home()
data_home = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
if not data_home.is_absolute():
    data_home = home / ".local/share"

def install(path, executable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or (path.exists() and "X-SonyMediaPicker-Managed=true\n" not in path.read_text(encoding="utf-8")):
        raise SystemExit(f"Will not replace an unrelated launcher: {path}")
    path.write_text(entry, encoding="utf-8")
    path.chmod(0o755 if executable else 0o644)
    print(f"Installed: {path}")

install(data_home / "applications" / "sony-media-picker.desktop")

desktop = home / "Desktop"
if shutil.which("xdg-user-dir"):
    try:
        result = subprocess.check_output(["xdg-user-dir", "DESKTOP"], text=True, timeout=5).strip()
        if result and Path(result).is_absolute():
            desktop = Path(result)
    except (OSError, subprocess.SubprocessError):
        pass

if desktop.is_dir() and desktop.resolve() != home.resolve():
    install(desktop / "Sony Media Picker.desktop", executable=True)
    print("If the desktop shortcut is untrusted, right-click it and choose Allow Launching or Trust and Launch.")
else:
    print("No separate desktop folder found. Use Sony Media Picker in your application menu.")

print("The launcher opens a terminal and your browser. Keep the terminal open while using the app.")
PY
