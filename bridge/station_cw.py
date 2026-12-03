"""Link to the station CW agent (cw-key.ps1).

Letters go to the station as text over a RustDesk tunnel (local 8452 ->
station 127.0.0.1:8452) and the station keys the SCU-17 itself, so nothing
depends on keystrokes or N1MM's Send CW window.

Protocol, one line each: W<wpm>, T<text>, X (stop), P (ping -> "OK ...").
"""

import socket
import threading
import time


class StationLink:
    def __init__(self, on_change=None, host="127.0.0.1", port=8452):
        self.host = host
        self.port = port
        self.on_change = on_change
        self.sock = None
        self.lock = threading.Lock()
        self.up = False
        self.wpm = None
        threading.Thread(target=self._loop, daemon=True).start()

    def _set_up(self, up):
        if up != self.up:
            self.up = up
            if self.on_change:
                self.on_change(up)

    def _write(self, line):
        with self.lock:
            if not self.sock:
                return False
            try:
                self.sock.sendall((line + "\n").encode("ascii", "ignore"))
                return True
            except OSError:
                self._close()
                return False

    def _close(self):
        try:
            self.sock.close()
        except Exception:
            pass
        self.sock = None
        self._set_up(False)

    def _loop(self):
        while True:
            if not self.sock:
                try:
                    s = socket.create_connection((self.host, self.port), timeout=3)
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    s.settimeout(3)
                    with self.lock:
                        self.sock = s
                    if self.wpm:
                        self._write(f"W{self.wpm}")
                except OSError:
                    time.sleep(2)
                    continue
            # ping, and only count the link as up when the station answers.
            # the RustDesk tunnel accepts the connection even when the far end
            # isn't there, so a connect alone proves nothing
            ok = False
            if self._write("P"):
                try:
                    with self.lock:
                        s = self.sock
                    ok = s is not None and s.recv(64).startswith(b"OK")
                except OSError:
                    ok = False
            if ok:
                self._set_up(True)
            else:
                with self.lock:
                    self._close()
            time.sleep(2)

    def set_wpm(self, wpm):
        self.wpm = int(wpm)
        self._write(f"W{self.wpm}")

    def send(self, c):
        return self.up and self._write("T" + c)

    def stop(self):
        self._write("X")
