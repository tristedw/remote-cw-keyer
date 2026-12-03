# Remote CW keyer bridge.
#
# Reads decoded letters from the paddle keyer, types them into RustDesk (and from
# there into N1MM), plays sidetone on the computer, and serves a control panel at
# http://127.0.0.1:7373
#
#   python bridge.py                      find the keyer, run, panel on :7373
#   python bridge.py --open-ui            also open the panel when the keyer plugs in
#   python bridge.py --list               list serial ports
#   python bridge.py PORT --debug         print elements, gaps and letters

import argparse
import ctypes
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import serial
from serial.tools import list_ports
from pynput.keyboard import Controller, Key, KeyCode

from station_cw import StationLink

EV_DOWN = 0x01
EV_UP = 0x02
FRAME_START = 0x1E
FRAME_END = 0x1F

HERE = Path(__file__).resolve().parent
CONFIG_PATH = Path.home() / ".config" / "remote-cw-keyer" / "config.json"

DEFAULTS = {
    "typing": True,
    "window": "RustDesk",
    "any_window": False,
    "sidetone_on": True,
    "sidetone_hz": 600,
    "volume": 0.3,
    "n1mm_auto": True,
    "close_after": 1.5,
    "notify": True,
    "open_ui": False,
    "open_wait": 0.7,
    "key_hold": 0.025,
    "send_mode": "station",
    "elements": True,
    "st_mode": "r",
    "st_delay": 20,
    "st_lead": 30,
    "st_hang": 800,
    "st_buffer": 300,
}

AGENT_PLIST = Path.home() / "Library" / "LaunchAgents" / "ca.ve7txk.remote-cw-keyer.plist"

# keyer setting name -> serial command letter
KEYER_CMDS = {
    "wpm": "W", "letter_gap": "L", "word_gap": "G", "memory": "M",
    "swap": "X", "piezo_on": "B", "piezo_hz": "P",
    "hid_on": "K", "auto_win": "A", "hid_close": "C",
    "iambic_b": "I", "debounce": "D", "open_key": "O", "open_mods": "N", "close_enter": "Z",
}
KEYER_KEYS = {v: k for k, v in KEYER_CMDS.items()}

kb = Controller()

# on a Mac pynput looks keys up by character, and for digits it can land on the
# numeric keypad. remote desktop passes those through as keypad keys, and with
# NumLock off on the far end 7 turns into Home, 1 into End, and so on. send the
# main keyboard key codes for everything CW can produce that isn't a letter.
MAC_KEYS = {
    "1": (18, False), "2": (19, False), "3": (20, False), "4": (21, False),
    "5": (23, False), "6": (22, False), "7": (26, False), "8": (28, False),
    "9": (25, False), "0": (29, False), "/": (44, False), "?": (44, True),
    ".": (47, False), ",": (43, False), "=": (24, False), " ": (49, False),
}


MAC_LETTERS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "o": 31, "u": 32,
    "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
}
# modifier bit -> (mac key code, flag mask). each mask carries the left-side device
# bit too (0x1 ctrl, 0x2 shift, 0x20 alt, 0x8 cmd). remote desktop apps check it,
# and a Control without it never reaches the far end.
MAC_MODS = {1: (59, 0x40000 | 0x1), 2: (56, 0x20000 | 0x2), 4: (58, 0x80000 | 0x20), 8: (55, 0x100000 | 0x8)}


class _MacKeys:
    """Posts key events straight to macOS. remote desktop apps track Control from
    'flags changed' events, so a Control held by pynput never reaches the far end."""

    CTRL = 0x40000 | 0x1
    FLAGS_CHANGED = 12

    def __init__(self):
        q = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        q.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        q.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
        q.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        q.CGEventSetType.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        q.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        q.CFRelease.argtypes = [ctypes.c_void_p]
        self.q = q

    def post(self, vk, down, flags=0, etype=None):
        q = self.q
        e = q.CGEventCreateKeyboardEvent(None, vk, down)
        if etype is not None:
            q.CGEventSetType(e, etype)
        q.CGEventSetFlags(e, flags)
        q.CGEventPost(0, e)
        q.CFRelease(e)

    def combo(self, vk, mods):
        held = [MAC_MODS[b] for b in (1, 2, 4, 8) if mods & b]
        flags = 0
        for code, mask in held:
            flags |= mask
            self.post(code, True, flags, self.FLAGS_CHANGED)
            time.sleep(0.02)
        self.post(vk, True, flags)
        time.sleep(0.03)
        self.post(vk, False, flags)
        time.sleep(0.02)
        for code, mask in reversed(held):
            flags &= ~mask
            self.post(code, False, flags, self.FLAGS_CHANGED)
            time.sleep(0.02)

    def tap(self, vk):
        self.post(vk, True)
        self.post(vk, False)


mac_keys = _MacKeys() if sys.platform == "darwin" else None


def carrier(vk, text):
    mac_keys.post(vk, True)
    time.sleep(0.01)
    for ch in text:
        press(ch)
    time.sleep(0.01)
    mac_keys.post(vk, False)


F16, F17, F18, F19 = 106, 64, 79, 80

# panel setting -> station agent option
STATION_OPTS = {"st_mode": "mode", "st_delay": "delay", "st_lead": "lead", "st_hang": "hang",
                "st_buffer": "buffer"}
B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def raw_carrier(text):
    # quick taps inside a held F17, about 15 ms for a whole element
    mac_keys.post(F17, True)
    for ch in text:
        vk = MAC_LETTERS.get(ch.lower())
        if vk is None:
            vk = MAC_KEYS[ch][0]
        mac_keys.post(vk, True)
        time.sleep(0.004)
        mac_keys.post(vk, False)
        time.sleep(0.002)
    mac_keys.post(F17, False)


def open_n1mm_cw(key="k", mods=1, wait=0.7):
    # Ctrl+K opens N1MM's Send CW window by default. the key and modifiers can be
    # changed in the panel, and the keyer uses the same ones in keyboard mode.
    key = (key or "k").lower()
    if mac_keys:
        vk = MAC_LETTERS.get(key) or MAC_KEYS.get(key, (40, False))[0]
        mac_keys.combo(vk, mods)
    else:
        held = [k for b, k in ((1, Key.ctrl), (2, Key.shift), (4, Key.alt), (8, Key.cmd)) if mods & b]
        for k in held:
            kb.press(k)
        kb.press(KeyCode.from_char(key))
        kb.release(KeyCode.from_char(key))
        for k in reversed(held):
            kb.release(k)
    # the first letter used to land before Send CW was open over RustDesk and
    # went into the callsign box instead
    time.sleep(wait)


def close_n1mm_cw():
    # Enter closes Send CW and lets whatever is queued finish. Ctrl+K would cut it off.
    if mac_keys:
        mac_keys.tap(36)
    else:
        kb.press(Key.enter)
        kb.release(Key.enter)


KEY_HOLD = [0.025]


def press(c):
    hold = KEY_HOLD[0]
    if c.isalpha():
        kb.press(c)
        time.sleep(hold)
        kb.release(c)
        return
    if sys.platform == "darwin" and c in MAC_KEYS:
        vk, shift = MAC_KEYS[c]
        key = KeyCode.from_vk(vk)
        if shift:
            kb.press(Key.shift)
        kb.press(key)
        time.sleep(hold)
        kb.release(key)
        if shift:
            kb.release(Key.shift)
    else:
        kb.type(c)


# ---------- config ----------

def load_config():
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text()))
    except Exception:
        pass
    return cfg


def save_config(cfg):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2))


# ---------- sidetone ----------

class Sidetone:
    """Sine tone keyed by the keyer's down/up events, with a short ramp so it doesn't click."""

    def __init__(self, hz, volume, rate=48000, ramp_ms=4):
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
            blocksize=64, latency="low", callback=self._cb,
        )
        self.stream.start()

    def _cb(self, out, frames, t, status):
        np = self.np
        with self.lock:
            target = 1.0 if self.on else 0.0
            hz, vol = self.hz, self.vol
        n = np.arange(frames)
        ph = self.phase + 2 * np.pi * hz * n / self.rate
        self.phase = float((ph[-1] + 2 * np.pi * hz / self.rate) % (2 * np.pi))
        if target > self.level:
            env = np.minimum(self.level + self.step * (n + 1), target)
        else:
            env = np.maximum(self.level - self.step * (n + 1), target)
        self.level = float(env[-1])
        out[:, 0] = (np.sin(ph) * env * vol).astype("float32")

    def key(self, down):
        with self.lock:
            self.on = down

    def set(self, hz=None, vol=None):
        with self.lock:
            if hz is not None:
                self.hz = hz
            if vol is not None:
                self.vol = vol

    def close(self):
        self.stream.stop()
        self.stream.close()


# ---------- focus + accessibility ----------

_focus_cache = {"t": 0.0, "name": None}


def _front_windows():
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _front_mac():
    # lsappinfo needs no accessibility permission. the app name is the first quoted bit:
    # "RustDesk" ASN:0x0-0x...: (in front)
    asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True).stdout.strip()
    out = subprocess.run(["lsappinfo", "info", "-only", "name", asn], capture_output=True, text=True).stdout
    m = re.search(r'"([^"]+)"', out)
    return m.group(1) if m else out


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


def can_type():
    # macOS only lets a process send keystrokes once it is allowed under Accessibility
    if sys.platform != "darwin":
        return True
    try:
        ax = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(ax.AXIsProcessTrusted())
    except Exception:
        return True


def ask_for_accessibility():
    # makes macOS list this process under Accessibility and show its own prompt,
    # so allowing it is one switch instead of hunting for the python binary
    if sys.platform != "darwin":
        return
    try:
        ax = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        cf = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        key = ctypes.c_void_p.in_dll(ax, "kAXTrustedCheckOptionPrompt")
        true = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
        keys = (ctypes.c_void_p * 1)(key)
        vals = (ctypes.c_void_p * 1)(true)
        cf.CFDictionaryCreate.restype = ctypes.c_void_p
        cf.CFDictionaryCreate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                          ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
        opts = cf.CFDictionaryCreate(
            None, keys, vals, 1,
            ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
            ctypes.addressof(ctypes.c_char.in_dll(cf, "kCFTypeDictionaryValueCallBacks")))
        ax.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
        ax.AXIsProcessTrustedWithOptions(opts)
    except Exception as e:
        print(f"couldn't ask for accessibility: {e}")


# ---------- keyer link ----------

def find_keyer():
    # pro micro / leonardo / nano show up with an arduino or usbmodem / usbserial name
    for p in list_ports.comports():
        desc = f"{p.device} {p.description} {p.manufacturer or ''}".lower()
        if any(k in desc for k in ("arduino", "usbmodem", "usbserial", "ch340", "32u4")):
            return p.device
    return None


class Bridge:
    def __init__(self, args):
        self.args = args
        self.cfg = load_config()
        self.keyer = {}
        self.port = None
        self.ser = None
        self.wlock = threading.Lock()
        self.subs = []
        self.subs_lock = threading.Lock()
        self.typed = queue.Queue()
        self.save_timer = None
        self.tone = None
        self.text = ""
        self.focus_ok = None
        self.opened_ui = False
        self.type_lock = threading.Lock()
        self.bridge_types = False
        self.cw_open = False
        self.last_typed = 0.0
        if self.cfg["sidetone_on"]:
            self._start_tone()
        KEY_HOLD[0] = float(self.cfg.get("key_hold", 0.025))
        self.station = None
        self.carrier_wpm = None
        self.station_pending = {}
        self.elq = queue.Queue()
        self.station = StationLink(on_change=self._station_changed)

    def _station_changed(self, up):
        print("\nstation keyer " + ("linked" if up else "not reachable, typing into N1MM instead"))
        self.emit("state", **self.state())

    # ----- events to the panel -----

    def emit(self, kind, **data):
        msg = json.dumps({"type": kind, **data})
        with self.subs_lock:
            for q in self.subs:
                q.put(msg)

    def subscribe(self):
        q = queue.Queue()
        with self.subs_lock:
            self.subs.append(q)
        return q

    def unsubscribe(self, q):
        with self.subs_lock:
            if q in self.subs:
                self.subs.remove(q)

    def state(self):
        return {
            "connected": self.ser is not None,
            "port": self.port,
            "keyer": self.keyer,
            "bridge": self.cfg,
            "can_type": can_type(),
            "focus_ok": self.focus_ok,
            "text": self.text[-200:],
            "login": AGENT_PLIST.exists(),
            "station": bool(self.station and self.station.up),
            "station_pending": bool(getattr(self, "station_pending", None)),
        }

    # ----- sidetone -----

    def _start_tone(self):
        try:
            self.tone = Sidetone(self.cfg["sidetone_hz"], self.cfg["volume"])
        except Exception as e:
            print(f"sidetone unavailable: {e}")
            self.tone = None

    def _stop_tone(self):
        if self.tone:
            self.tone.close()
            self.tone = None

    # ----- serial -----

    def send(self, line):
        with self.wlock:
            if self.ser:
                try:
                    self.ser.write(f"{line}\n".encode())
                except serial.SerialException:
                    pass

    def set_keyer(self, key, value):
        if key not in KEYER_CMDS:
            return
        self.send(f"{KEYER_CMDS[key]}{int(value)}")
        self.keyer[key] = int(value)
        # save to the keyer's eeprom once the slider settles
        if self.save_timer:
            self.save_timer.cancel()
        self.save_timer = threading.Timer(0.8, lambda: self.send("E"))
        self.save_timer.start()

    def set_bridge(self, key, value):
        if key not in DEFAULTS:
            return
        kind = type(DEFAULTS[key])
        self.cfg[key] = kind(value) if kind is not bool else bool(value)
        save_config(self.cfg)
        if key == "st_mode":
            self.cfg["elements"] = self.cfg[key] == "r"
            save_config(self.cfg)
        if key in STATION_OPTS:
            self.station_pending[STATION_OPTS[key]] = self.cfg[key]
            threading.Thread(target=self.push_station, daemon=True).start()
        if key == "key_hold":
            KEY_HOLD[0] = float(self.cfg[key])
        if key == "n1mm_auto":
            self.set_keyer("auto_win", 1 if self.cfg[key] else 0)
        if key == "sidetone_on":
            self._start_tone() if self.cfg[key] and not self.tone else None
            self._stop_tone() if not self.cfg[key] else None
        elif key in ("sidetone_hz", "volume") and self.tone:
            self.tone.set(hz=self.cfg["sidetone_hz"], vol=self.cfg["volume"])
        self.emit("state", **self.state())

    def claim_typing(self):
        # only take typing over from the keyer when this process is actually
        # allowed to send keystrokes, otherwise nothing would get typed at all
        ok = can_type()
        self.send("H1" if ok else "H0")
        self.bridge_types = ok

    def watch_permission(self):
        # pick up a newly granted Accessibility permission without a restart
        while True:
            time.sleep(5)
            if self.ser is not None and can_type() != self.bridge_types:
                self.claim_typing()
                self.emit("state", **self.state())

    def set_login(self, on):
        if sys.platform != "darwin":
            return
        uid = os.getuid()
        if on:
            subprocess.run([str(HERE / "install-agent.sh")], capture_output=True)
        else:
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(AGENT_PLIST)], capture_output=True)
            AGENT_PLIST.unlink(missing_ok=True)

    def parse_report(self, body):
        for tok in body.split():
            k, v = tok[0], tok[1:]
            if k in KEYER_KEYS and v.isdigit():
                self.keyer[KEYER_KEYS[k]] = int(v)
            elif k == "V":
                self.keyer["version"] = int(v) if v.isdigit() else v
        self.emit("state", **self.state())

    def connect(self):
        while True:
            port = self.args.port or find_keyer()
            if port:
                try:
                    s = serial.Serial(port, 115200, timeout=0.2)
                    time.sleep(1.5)  # some boards reset when the port opens
                    self.ser, self.port = s, port
                    a = self.args
                    for key, val in (("wpm", a.wpm), ("letter_gap", a.letter_gap and round(a.letter_gap * 10)),
                                     ("word_gap", a.word_gap and round(a.word_gap * 10)), ("memory", a.memory)):
                        if val is not None:
                            self.send(f"{KEYER_CMDS[key]}{val}")
                    self.send("S1")
                    self.claim_typing()
                    self.send(f"A{1 if self.cfg['n1mm_auto'] else 0}")
                    self.send(f"C{int(self.cfg['close_after'] * 10)}")
                    self.send("Q")
                    print(f"keyer on {port}")
                    self.cfg["notify"] and notify("Keyer connected", f"{self.keyer.get('wpm', '')} wpm. Panel at 127.0.0.1:{self.args.ui_port}")
                    self.emit("state", **self.state())
                    if (self.args.open_ui or self.cfg["open_ui"]) and not self.opened_ui:
                        self.opened_ui = True
                        open_panel(self.args.ui_port)
                    return
                except serial.SerialException as e:
                    print(f"can't open {port}: {e}")
            self.emit("state", **self.state())
            time.sleep(2)

    def drop(self):
        if self.tone:
            self.tone.key(False)
        try:
            self.ser.close()
        except Exception:
            pass
        self.ser = None
        self.opened_ui = False
        print("keyer unplugged, waiting")
        self.cfg["notify"] and notify("Keyer unplugged", "Waiting for it to come back")
        self.emit("state", **self.state())

    # ----- typing -----

    def typer(self):
        warned = False
        threading.Thread(target=self._closer, daemon=True).start()
        while True:
            c = self.typed.get()
            if not self.cfg["typing"]:
                continue
            if self.cfg.get("send_mode") == "station":
                if self.cfg.get("elements"):
                    continue
                wpm = self.keyer.get("wpm")
                if self.station.up:
                    if wpm and wpm != self.station.wpm:
                        self.station.set_wpm(wpm)
                    if c != "?":
                        self.station.send(c)
                    continue
                if mac_keys and self.bridge_types and (self.cfg["any_window"] or self._target_ok()):
                    if self.station_pending:
                        self.push_station()
                    with self.type_lock:
                        if wpm and wpm != self.carrier_wpm:
                            carrier(F18, str(wpm))
                            self.carrier_wpm = wpm
                        carrier(F19, c.lower())
                    continue
            if not self.bridge_types:
                continue
            ok = self.cfg["any_window"] or self._target_ok()
            if ok != self.focus_ok:
                self.focus_ok = ok
                self.emit("focus", ok=ok, app=front_name())
            if not ok:
                print(f"\ndropped '{c}', {front_name()} in front")
                if not warned:
                    print(f"\n'{self.cfg['window']}' not in front, dropping letters")
                    warned = True
                continue
            warned = False
            with self.type_lock:
                if self.cfg["n1mm_auto"] and not self.cw_open:
                    if c == " ":
                        continue  # nothing to send yet, don't open the window for a space
                    open_n1mm_cw(chr(self.keyer.get("open_key", 107)), self.keyer.get("open_mods", 1),
                                 float(self.cfg.get("open_wait", 0.7)))
                    self.cw_open = True
                    self.emit("cw_window", open=True)
                press(c.lower())
                self.last_typed = time.monotonic()

    def push_station(self):
        if not (mac_keys and self.bridge_types and (self.cfg["any_window"] or self._target_ok())):
            return
        with self.type_lock:
            while self.station_pending:
                k, v = self.station_pending.popitem()
                carrier(F16, f"{k}={v}")
                time.sleep(0.05)
        self.emit("state", **self.state())

    def element_sender(self):
        # each dit or dah goes out with the exact gap before it, as measured here.
        # the station replays that timing, so nothing is decoded on the way
        while True:
            dur, gap = self.elq.get()
            if not self.cfg["typing"] or not (mac_keys and self.bridge_types):
                continue
            if not (self.cfg["any_window"] or self._target_ok()):
                continue
            wpm = self.keyer.get("wpm") or 28
            dah = dur > 2 * (1.2 / wpm)
            g = 1295 if gap is None else max(0, min(1295, int(round(gap * 100))))
            code = ("B" if dah else "A") + B36[g // 36] + B36[g % 36]
            with self.type_lock:
                if self.station_pending:
                    while self.station_pending:
                        k, v = self.station_pending.popitem()
                        carrier(F16, f"{k}={v}")
                if wpm != self.carrier_wpm:
                    carrier(F18, str(wpm))
                    self.carrier_wpm = wpm
                raw_carrier(code)

    def _closer(self):
        # close N1MM's Send CW window once the operator stops. Enter closes it
        # without cutting off what's still going out.
        while True:
            time.sleep(0.1)
            if not self.cw_open:
                continue
            if time.monotonic() - self.last_typed < self.cfg["close_after"]:
                continue
            with self.type_lock:
                if (self.cw_open and self.keyer.get("close_enter", 1)
                        and (self.cfg["any_window"] or self._target_ok())):
                    close_n1mm_cw()
                self.cw_open = False
                self.emit("cw_window", open=False)

    def _target_ok(self):
        name = front_name()
        if name is None:
            return True
        return self.cfg["window"].lower() in name.lower()

    # ----- main loop -----

    def run(self):
        threading.Thread(target=self.typer, daemon=True).start()
        threading.Thread(target=self.element_sender, daemon=True).start()
        threading.Thread(target=self.watch_permission, daemon=True).start()
        self.connect()
        dit = lambda: 1.2 / (self.keyer.get("wpm") or 28)
        t_down = t_up = 0.0
        el_gap = None
        frame = None
        while True:
            try:
                data = self.ser.read(self.ser.in_waiting or 1)
            except (serial.SerialException, OSError, TypeError, AttributeError):
                self.drop()
                self.connect()
                continue

            for byte in data:
                now = time.perf_counter()
                if frame is not None:
                    if byte == FRAME_END:
                        self.parse_report(frame)
                        frame = None
                    else:
                        frame += chr(byte)
                    continue
                if byte == FRAME_START:
                    frame = ""
                    continue

                if byte == EV_DOWN:
                    if self.tone:
                        self.tone.key(True)
                    gap = (now - t_up) * 1000 if t_up else None
                    if self.args.debug and t_up and (now - t_up) / dit() > 1.4:
                        print(f" ({(now - t_up) / dit():.1f})", end=" ", flush=True)
                    el_gap = (now - t_up) if t_up else None
                    t_down = now
                    self.emit("down", gap=gap)
                    continue
                if byte == EV_UP:
                    if self.tone:
                        self.tone.key(False)
                    dur = (now - t_down) * 1000
                    if self.args.debug:
                        print("-" if dur / 1000 / dit() > 2 else ".", end="", flush=True)
                    t_up = now
                    self.emit("up", dur=dur)
                    if self.cfg.get("send_mode") == "station" and self.cfg.get("elements"):
                        self.elq.put((dur / 1000, el_gap))
                    continue

                c = chr(byte)
                if not c.isprintable():
                    continue
                if self.args.debug:
                    print(f"={c}", end="  " if c == " " else "", flush=True)
                else:
                    sys.stdout.write(c)
                    sys.stdout.flush()
                self.text = (self.text + c)[-400:]
                self.emit("char", c=c)
                self.typed.put(c)


# ---------- control panel ----------

def notify(title, text):
    if sys.platform != "darwin":
        return
    script = f'display notification "{text}" with title "Remote CW keyer" subtitle "{title}"'
    subprocess.Popen(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_panel(port):
    url = f"http://127.0.0.1:{port}"
    if sys.platform == "darwin":
        subprocess.Popen(["open", url])
    elif sys.platform == "win32":
        os.startfile(url)
    else:
        subprocess.Popen(["xdg-open", url])


def make_handler(bridge):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                body = (HERE / "panel.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/state":
                self._json(bridge.state())
            elif self.path == "/api/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                q = bridge.subscribe()
                try:
                    self.wfile.write(f"data: {json.dumps({'type': 'state', **bridge.state()})}\n\n".encode())
                    self.wfile.flush()
                    while True:
                        try:
                            msg = q.get(timeout=15)
                            self.wfile.write(f"data: {msg}\n\n".encode())
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    bridge.unsubscribe(q)
            else:
                self.send_error(404)

        def do_POST(self):
            # only accept requests from the panel itself
            origin = self.headers.get("Origin", "")
            if origin and not origin.startswith(("http://127.0.0.1", "http://localhost")):
                return self.send_error(403)
            n = int(self.headers.get("Content-Length", 0))
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                return self.send_error(400)
            if self.path == "/api/keyer":
                for k, v in data.items():
                    bridge.set_keyer(k, v)
                bridge.emit("state", **bridge.state())
            elif self.path == "/api/bridge":
                for k, v in data.items():
                    bridge.set_bridge(k, v)
            elif self.path == "/api/test-send":
                # push text through the same path the keyer's letters take
                for c in str(data.get("text", ""))[:200]:
                    bridge.typed.put(c)
            elif self.path == "/api/reset-keyer":
                bridge.send("R")
            elif self.path == "/api/tone-test":
                if bridge.tone:
                    def beep():
                        bridge.tone.key(True)
                        time.sleep(0.6)
                        bridge.tone.key(False)
                    threading.Thread(target=beep, daemon=True).start()
            elif self.path == "/api/login":
                on = bool(data.get("on"))
                # turning it off from the agent itself ends this process, so reply first
                threading.Timer(0.3, bridge.set_login, args=(on,)).start()
            elif self.path == "/api/clear":
                bridge.text = ""
                bridge.emit("state", **bridge.state())
            elif self.path == "/api/accessibility":
                if sys.platform == "darwin":
                    subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"])
            else:
                return self.send_error(404)
            self._json({"ok": True})

    return Handler


def main():
    ap = argparse.ArgumentParser(description="paddle keyer to RustDesk bridge")
    ap.add_argument("port", nargs="?", help="serial port of the keyer (found automatically if left out)")
    ap.add_argument("--wpm", type=int, help="set keyer speed on connect")
    ap.add_argument("--letter-gap", type=float, metavar="DITS", help="silence that ends a letter")
    ap.add_argument("--word-gap", type=float, metavar="DITS", help="silence that ends a word")
    ap.add_argument("--memory", type=int, metavar="PCT", help="%% of an element before the other paddle is remembered")
    ap.add_argument("--ui-port", type=int, default=7373, help="control panel port (default 7373)")
    ap.add_argument("--open-ui", action="store_true", help="open the control panel when the keyer plugs in")
    ap.add_argument("--debug", action="store_true", help="print elements, gaps and decoded letters")
    ap.add_argument("--list", action="store_true", help="list serial ports and exit")
    args = ap.parse_args()

    if args.list:
        for p in list_ports.comports():
            print(f"{p.device}  {p.description}")
        return

    bridge = Bridge(args)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.ui_port), make_handler(bridge))
    except OSError:
        print(f"port {args.ui_port} is busy, is the bridge already running? opening the panel instead")
        open_panel(args.ui_port)
        return
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"control panel on http://127.0.0.1:{args.ui_port}")
    if not can_type():
        print("this process can't type yet: allow Python under System Settings > Privacy & Security > Accessibility")
        ask_for_accessibility()

    try:
        bridge.run()
    finally:
        if bridge.tone:
            bridge.tone.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
