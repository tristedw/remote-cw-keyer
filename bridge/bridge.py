# Reads decoded CW chars from the paddle keyer and types them into RustDesk.
#
#   pip install -r requirements.txt
#   python bridge.py COM5 --wpm 22                    (Windows)
#   python bridge.py /dev/cu.usbmodem1101 --wpm 22    (macOS)
#   python bridge.py PORT --any-window                (type into whatever has focus)

import argparse
import subprocess
import sys
import time

import serial
from serial.tools import list_ports
from pynput.keyboard import Controller

kb = Controller()

_focus_cache = {"t": 0.0, "name": None}


def _front_windows():
    import ctypes
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _front_mac():
    # lsappinfo needs no accessibility permission
    asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True).stdout.strip()
    out = subprocess.run(["lsappinfo", "info", "-only", "name", asn], capture_output=True, text=True).stdout
    # "LSDisplayName"="RustDesk"
    return out.split("=", 1)[1].strip().strip('"') if "=" in out else out


def front_name():
    # cached so we are not shelling out on every character
    now = time.monotonic()
    if now - _focus_cache["t"] < 0.3:
        return _focus_cache["name"]
    name = None
    try:
        if sys.platform == "win32":
            name = _front_windows()
        elif sys.platform == "darwin":
            name = _front_mac()
    except Exception:
        name = None
    _focus_cache.update(t=now, name=name)
    return name


def target_ok(match, any_window):
    if any_window:
        return True
    name = front_name()
    if name is None:
        return True  # can't check on this OS, let it through
    return match.lower() in name.lower()


def open_port(port, wpm):
    while True:
        try:
            s = serial.Serial(port, 115200, timeout=0.1)
            time.sleep(2)  # some boards reset when the port opens
            if wpm:
                s.write(f"W{wpm}\n".encode())
            print(f"connected {port}" + (f" @ {wpm} wpm" if wpm else ""))
            return s
        except serial.SerialException as e:
            print(f"can't open {port}: {e}, retrying")
            time.sleep(2)


def main():
    ap = argparse.ArgumentParser(description="paddle keyer to RustDesk bridge")
    ap.add_argument("port", nargs="?", help="serial port of the keyer")
    ap.add_argument("--wpm", type=int, help="set keyer speed on connect")
    ap.add_argument("--window", default="RustDesk", help="focused window/app must contain this")
    ap.add_argument("--any-window", action="store_true", help="skip the focus check")
    ap.add_argument("--list", action="store_true", help="list serial ports and exit")
    args = ap.parse_args()

    if args.list or not args.port:
        for p in list_ports.comports():
            print(f"{p.device}  {p.description}")
        return

    s = open_port(args.port, args.wpm)
    warned = False

    while True:
        try:
            b = s.read(1)
        except serial.SerialException:
            print("\nlost port, reconnecting")
            s.close()
            s = open_port(args.port, args.wpm)
            continue

        if not b:
            continue

        c = b.decode(errors="ignore")
        if not c:
            continue

        if not target_ok(args.window, args.any_window):
            if not warned:
                print(f"\n'{args.window}' not focused, dropping chars")
                warned = True
            continue
        warned = False

        kb.type(c.lower())
        sys.stdout.write(c)
        sys.stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
