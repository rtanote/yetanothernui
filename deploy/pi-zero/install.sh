#!/usr/bin/env bash
# Raspberry Pi Zero W installer (ARMv6). Shares the Pi with whats-spinning,
# following the same layout: /home/pi/dev/<project>/venv + systemd.
# Usage (on the Pi):  cd ~/dev/yetanothernui && ./deploy/pi-zero/install.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$APP_DIR"
echo "App dir: $APP_DIR"

# 1. Python >= 3.11 (Raspberry Pi OS Bookworm or later)
python3 - <<'PY'
import sys
if sys.version_info < (3, 11):
    sys.exit(f"Python {sys.version.split()[0]} is too old; need >= 3.11 (Bookworm or later).")
print("Python", sys.version.split()[0], "OK")
PY

# 2. System packages
sudo apt-get update
sudo apt-get install -y python3-venv python3-dev build-essential bluez
sudo usermod -aG bluetooth "$(whoami)"
sudo systemctl enable --now bluetooth

# 3. venv + deps (pip uses piwheels on Raspberry Pi OS; a source build of
#    dbus-fast can take a while on the Pi Zero W)
if [ ! -d venv ]; then
    python3 -m venv venv
fi
venv/bin/pip install --upgrade pip
venv/bin/pip install -r deploy/pi-zero/requirements-pi.txt
venv/bin/pip install --no-deps -e .

# 4. Config
if [ ! -f config.yaml ]; then
    echo "config.yaml not found: copy it from the Mac (scp) and re-run." >&2
    exit 1
fi
chmod 600 config.yaml
sudo mkdir -p /var/log/light-controller
sudo chown "$(whoami)" /var/log/light-controller
if ! grep -q '/var/log/light-controller/app.log' config.yaml; then
    echo "NOTE: set logging.file to /var/log/light-controller/app.log in config.yaml"
fi

# 5. systemd
sudo cp deploy/pi-zero/light-controller.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable light-controller

echo
echo "Done. Start with:  sudo systemctl start light-controller"
echo "Logs:              journalctl -u light-controller -f"
