#!/bin/zsh
# double click to start the keyer bridge for RustDesk + N1MM
# settings live on the keyer and in the control panel at http://127.0.0.1:7373
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt
fi
clear
echo "remote cw keyer"
echo "  1. connect RustDesk to the station"
echo "  2. in N1MM click the Entry window and press Ctrl+K"
echo "  3. keep RustDesk in front and send"
echo "control panel: http://127.0.0.1:7373   Ctrl+C to stop"
echo
exec .venv/bin/python bridge.py --open-ui "$@"
