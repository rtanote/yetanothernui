#!/usr/bin/env bash
# Installation script for Raspberry Pi (production).
# Development on macOS does not need this; just run `uv run python -m light_controller`.
set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-/home/pi/light-controller}"

if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
fi

echo "Syncing dependencies with uv..."
cd "$INSTALL_DIR"
uv sync --no-dev

echo "Preparing log directory..."
sudo mkdir -p /var/log/light-controller
sudo chown "$(whoami)" /var/log/light-controller

echo "Installing systemd service..."
sudo cp light-controller.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable light-controller

echo "Done. Edit config.yaml (set LINE credentials and log path), then:"
echo "  sudo systemctl start light-controller"
