# Reads decoded CW chars from the paddle keyer and types them into RustDesk.
#
#   pip install -r requirements.txt
#   python bridge.py COM5 --wpm 28                    (Windows)
#   python bridge.py /dev/cu.usbmodem101 --wpm 28     (macOS)
#   python bridge.py PORT --any-window                (type into whatever has focus)
#   python bridge.py PORT --sidetone 600              (sidetone on the computer speakers)

import argparse
import subprocess
import sys
import threading
import time

import serial
from serial.tools import list_ports
from pynput.keyboard import Controller

EV_DOWN = 0x01
EV_UP = 0x02

kb = Controller()

_focus_cache = {"t": 0.0, "name": None}


class Sidetone:
    """Sine tone that follows key down/up from the keyer, with a short ramp so it doesn't click."""

    def __init__(self, hz, volume=0.3, rate=48000, ramp_ms=4):
        import numpy as np
        import sounddevice as sd

        self.np = np
        self.hz = hz
        self.vol = volume
        self.rate = rate
        self.step = 1.0 / max(1, int(rate * ramp_ms / 1000))
        self.phase = 0.0
        self.level = 0.0
        self.on = False
        self.lock = threading.Lock()
        self.stream = sd.OutputStream(
            samplerate=rate, channels=1, dtype="float32",
            blocksize=128, latency="low", callback=self._cb,
        )
        self.stream.start()

    def _cb(self, out, frames, t, status):
        np = self.np
        with self.lock:
            target = 1.0 if self.on else 0.0
        n = np.arange(frames)
        ph = self.phase + 2 * np.pi * self.hz * n / self.rate
        self.phase = float((ph[-1] + 2 * np.pi * self.hz / self.rate) % (2 * np.pi))

        if target > self.level:
            env = np.minimum(self.level + self.step * (n + 1), target)
        else:
            env = np.maximum(self.level - self.step * (n + 1), target)
        self.level = float(env[-1])

        out[:, 0] = (np.sin(ph) * env * self.vol).astype("float32")

    def key(self, down):
        with self.lock:
            self.on = down

    def close(self):
        self.stream.stop()
        self.stream.close()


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
    return out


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


def open_port(port, wpm, events):
    while True:
        try:
            s = serial.Serial(port, 115200, timeout=0.05)
            time.sleep(2)  # some boards reset when the port opens
            if wpm:
                s.write(f"W{wpm}\n".encode())
            s.write(b"S1\n" if events else b"S0\n")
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
    ap.add_argument("--sidetone", type=int, metavar="HZ", help="play sidetone on the computer at this pitch")
    ap.add_argument("--volume", type=float, default=0.3, help="sidetone volume 0 to 1")
    ap.add_argument("--list", action="store_true", help="list serial ports and exit")
    args = ap.parse_args()

    if args.list or not args.port:
        for p in list_ports.comports():
            print(f"{p.device}  {p.description}")
        return

    tone = Sidetone(args.sidetone, args.volume) if args.sidetone else None
    s = open_port(args.port, args.wpm, tone is not None)
    warned = False

    try:
        while True:
            try:
                data = s.read(64)
            except serial.SerialException:
                if tone:
                    tone.key(False)
                print("\nlost port, reconnecting")
                s.close()
                s = open_port(args.port, args.wpm, tone is not None)
                continue

            for byte in data:
                if byte == EV_DOWN:
                    if tone:
                        tone.key(True)
                    continue
                if byte == EV_UP:
                    if tone:
                        tone.key(False)
                    continue

                c = chr(byte)
                if not c.isprintable():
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
    finally:
        if tone:
            tone.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
