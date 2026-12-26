#!/bin/bash
# Installs what Sam's SDR Scanner needs. For Debian, Ubuntu and Raspberry Pi OS.
set -e
echo "Installing (you may be asked for your password)..."
sudo apt-get update
sudo apt-get install -y python3 python3-pil bluez rtl-433 iw
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "This needs Python 3.10 or newer. You have $(python3 --version)."; exit 1; }
echo
if bluetoothctl list 2>/dev/null | grep -q Controller; then echo "Bluetooth: found"; else echo "Bluetooth: none found. Plug in an adapter, or start with --no-bluetooth"; fi
if ! command -v nmcli >/dev/null; then echo "Wi-Fi: NetworkManager isn't installed, so Wi-Fi will be left out"; elif nmcli -t -f TYPE device 2>/dev/null | grep -qx wifi; then echo "Wi-Fi: found"; else echo "Wi-Fi: no adapter found, so Wi-Fi will be left out"; fi
if lsusb 2>/dev/null | grep -qiE '0bda:(2832|2838)'; then echo "RTL-SDR dongle: found"; else echo "RTL-SDR dongle: none found. Plug one in, or start with --no-radio"; fi
echo
echo "Done. Start it with:  python3 scanner.py"
