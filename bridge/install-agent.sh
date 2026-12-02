#!/bin/zsh
# installs the bridge as a login agent so it runs in the background all the time
# and picks the keyer up whenever it is plugged in
set -e
cd "$(dirname "$0")"
[ -d .venv ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt; }
PLIST="$HOME/Library/LaunchAgents/ca.ve7txk.remote-cw-keyer.plist"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>ca.ve7txk.remote-cw-keyer</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PWD/.venv/bin/python</string>
    <string>-u</string>
    <string>$PWD/bridge.py</string>
  </array>
  <key>WorkingDirectory</key><string>$PWD</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>/tmp/remote-cw-keyer.log</string>
  <key>StandardErrorPath</key><string>/tmp/remote-cw-keyer.log</string>
</dict>
</plist>
PL
launchctl bootout gui/$(id -u) "$PLIST" 2>/dev/null || true
launchctl bootstrap gui/$(id -u) "$PLIST"
echo "installed. panel: http://127.0.0.1:7373   log: /tmp/remote-cw-keyer.log"
echo "to remove: launchctl bootout gui/$(id -u) $PLIST && rm $PLIST"
