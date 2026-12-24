#!/usr/bin/env bash
set -euo pipefail
# Optional engine, kept outside this repository and installed without sudo.
root="${XDG_DATA_HOME:-$HOME/.local/share}/sony-media-picker/osmo-client"
mkdir -p "$(dirname "$root")"
if [[ ! -e "$root" ]]; then
  git clone --depth 1 --branch v1.7.0 https://github.com/luisreysan/osmo-client.git "$root"
elif [[ "$(git -C "$root" describe --tags --exact-match 2>/dev/null || true)" != "v1.7.0" ]]; then
  echo "Existing engine is not v1.7.0. Move it aside before reinstalling." >&2
  exit 1
fi
python3 -m venv "$root/.venv"
"$root/.venv/bin/python" -m pip install --only-binary=:all: -r "$root/requirements.txt"
(cd "$root" && "$root/.venv/bin/python" -c 'import osmo_client')
echo "DJI engine installed. Restart Sony Media Picker and select DJI wireless."
