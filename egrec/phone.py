"""Send a clip to your phone: a QR code for the clip; the phone, on the same Wi-Fi, opens a small page served from this
PC and downloads it. Nothing goes through the internet or a cloud. The page is only on the local network (bound to this
PC's address there, and only private addresses may ask). The link has a random part nobody can guess, and works only
while the code is shown, until the file has been sent once, and for 15 minutes if nobody opens it. It serves exactly
three things (the page, the clip's picture, the clip) and never a path asked for. Windows' firewall asks, the first
time, whether Hindsight may take connections on private networks."""
from __future__ import annotations

import ctypes
import hmac
import html
import ipaddress
import mimetypes
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget

from . import eg_theme as theme
from . import qr
from .engine import size_text
from .i18n import tr
from .widgets import Combo, accent_button, button

theme.GLYPHS.setdefault("phone", 0xE8EA)

EXPIRES = 15 * 60          # seconds a code is good for while nobody fetches anything
MAX_WRONG = 20             # wrong links asked for before it stops (someone guessing)
MAX_CLIENTS = 6            # connections at once
CHUNK = 1 << 20            # bytes read and sent at a time


class _Unicast(ctypes.Structure):
    pass


_Unicast._fields_ = [("length", wintypes.ULONG), ("flags", wintypes.DWORD), ("next", ctypes.POINTER(_Unicast)),
                     ("sockaddr", ctypes.c_void_p), ("sockaddr_len", ctypes.c_int)]


class _Adapter(ctypes.Structure):
    pass


_Adapter._fields_ = [("length", wintypes.ULONG), ("if_index", wintypes.DWORD), ("next", ctypes.POINTER(_Adapter)),
                     ("adapter_name", ctypes.c_char_p), ("unicast", ctypes.POINTER(_Unicast)),
                     ("anycast", ctypes.c_void_p), ("multicast", ctypes.c_void_p), ("dns", ctypes.c_void_p),
                     ("dns_suffix", ctypes.c_wchar_p), ("description", ctypes.c_wchar_p),
                     ("friendly_name", ctypes.c_wchar_p), ("physical", ctypes.c_ubyte * 8),
                     ("physical_len", wintypes.ULONG), ("flags", wintypes.ULONG), ("mtu", wintypes.ULONG),
                     ("if_type", wintypes.ULONG), ("oper_status", ctypes.c_int), ("ipv6_if_index", wintypes.DWORD),
                     ("zone_indices", wintypes.ULONG * 16), ("prefix", ctypes.c_void_p),
                     ("tx_speed", ctypes.c_uint64), ("rx_speed", ctypes.c_uint64), ("wins", ctypes.c_void_p),
                     ("gateway", ctypes.c_void_p)]

# adapters a phone on the same Wi-Fi can't reach this PC through: VPNs and tunnels (they take the internet's route
# while on), virtual machines' and WSL's own networks
_NOT_LAN = ("virtual", "vpn", "tap-", "tunnel", "wireguard", "wintun", "tailscale", "zerotier", "hamachi", "anyconnect",
            "fortinet", "pangp", "nordlynx", "openvpn", "hyper-v", "vethernet", "virtualbox", "vmware", "wsl",
            "loopback", "bluetooth")


def _adapters() -> list[tuple[str, str, int]]:
    """(IPv4 address, the adapter's name, rank) of the adapters that are up: 0 a Wi-Fi or cable adapter with a way
    out (a gateway), 1 another adapter with one, 2 one without, 3 a VPN's or a virtual machine's."""
    out = []
    try:
        get = ctypes.WinDLL("iphlpapi").GetAdaptersAddresses
        get.argtypes = [wintypes.ULONG, wintypes.ULONG, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG)]
        get.restype = wintypes.ULONG
        flags = 0x2 | 0x4 | 0x8 | 0x80          # skip anycast, multicast, DNS servers; include gateways
        size = wintypes.ULONG(16 << 10)
        for _ in range(3):
            buf = ctypes.create_string_buffer(size.value)
            r = get(2, flags, None, buf, ctypes.byref(size))                    # AF_INET
            if r != 111:                                                        # ERROR_BUFFER_OVERFLOW: bigger
                break
        if r != 0:
            return []
        a = ctypes.cast(buf, ctypes.POINTER(_Adapter))
        while a:
            ad = a.contents
            if ad.oper_status == 1:                                             # up
                name = ad.friendly_name or ""
                text = f"{name} {ad.description or ''}".lower()
                virtual = any(k in text for k in _NOT_LAN) or ad.if_type in (23, 53, 131)   # PPP, virtual, tunnel
                rank = 3 if virtual else (0 if ad.if_type in (6, 71) else 1) if ad.gateway else 2
                u = ad.unicast
                while u:
                    sa = u.contents.sockaddr
                    if sa and ctypes.c_ushort.from_address(sa).value == 2:      # AF_INET
                        out.append((socket.inet_ntoa(ctypes.string_at(sa + 4, 4)), name, rank))
                    u = u.contents.next
            a = ad.next
    except (OSError, AttributeError, ValueError):
        return []
    return out


def address_names() -> dict[str, str]:
    """Each address's adapter, as Windows names it ("Wi-Fi", "Ethernet 2"), for choosing among them."""
    return {a: n for a, n, _ in _adapters() if n}


def local_addresses() -> list[str]:
    """This PC's private IPv4 addresses a phone on the same network may reach it at, the likeliest first: a Wi-Fi or
    cable adapter's, the one the internet traffic leaves by first among them, before a VPN's or a virtual machine's
    (which a phone can't reach; a VPN that's on takes the internet's route). A UDP socket "connected" to a
    documentation address only picks the route: nothing is sent."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        found += [i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    out = []
    for a in found:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if ip.is_private and not ip.is_loopback and not ip.is_link_local and a not in out:
            out.append(a)
    ranks = {a: r for a, _, r in _adapters()}
    out.sort(key=lambda a: ranks.get(a, 2))      # stable: the internet's route first among equals
    return out


def _client_ok(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def _ascii_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._ ()-]", "_", name) or "clip"


class Share:
    """One file offered at one link. Thread-safe: the server's threads write, the dialog reads."""

    def __init__(self, path: str, host: str, thumb: str = "", port: int = 0):
        self.path = path
        self.name = os.path.basename(path)
        self.size = os.path.getsize(path)
        self.thumb = thumb if thumb and os.path.isfile(thumb) else ""
        self.token = secrets.token_urlsafe(18)
        self.state = "waiting"              # waiting, opened, sending, sent, stopped, expired, refused
        self.wrong = 0
        self.started = self.active = time.monotonic()
        self._lock = threading.Lock()
        self._have: list[list[int]] = []    # byte ranges sent, [start, end), merged
        self.sent = 0
        self._server = _Server((host, port), _Handler)
        self._server.share = self
        self.host, self.port = host, self._server.server_address[1]
        self.file_path = "/{}/f/{}".format(self.token, urllib.parse.quote(self.name))
        self.url = f"http://{host}:{self.port}/{self.token}/"
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.2},
                                        name="phone share", daemon=True)
        self._thread.start()

    # ---- what the server's threads call
    @property
    def stopped(self) -> bool:
        return self.state in ("sent", "stopped", "expired", "refused")

    def route(self, raw: str) -> str | None:
        """What a path asks for: "page", "thumb" or "file"; None for anything else."""
        path = urllib.parse.urlsplit(raw).path
        parts = path.split("/")
        if len(parts) < 3 or not hmac.compare_digest(parts[1].encode(), self.token.encode()):
            return None
        rest = "/".join(parts[2:])
        if rest == "":
            return "page"
        if rest == "thumb.jpg" and self.thumb:
            return "thumb"
        if hmac.compare_digest(path.encode(), self.file_path.encode()):
            return "file"
        return None

    def asked_wrong(self):
        with self._lock:
            self.wrong += 1
            many = self.wrong >= MAX_WRONG
        if many:
            self.stop("refused")

    def touched(self, what: str):
        self.active = time.monotonic()
        if what == "page" and self.state == "waiting":
            self.state = "opened"

    def got(self, start: int, n: int):
        """n bytes from start went out. Once every byte has gone out at least once, it's sent."""
        if n <= 0:
            return
        with self._lock:
            self.active = time.monotonic()
            a, b = start, start + n
            out = []
            for x, y in self._have:
                if y < a or x > b:
                    out.append([x, y])
                else:
                    a, b = min(a, x), max(b, y)
            out.append([a, b])
            out.sort()
            self._have = out
            self.sent = sum(y - x for x, y in out)
            done = self.sent >= self.size
            if self.state in ("waiting", "opened"):
                self.state = "sending"
        if done:
            self.stop("sent")

    # ---- what the dialog calls
    @property
    def progress(self) -> float:
        return 1.0 if self.size == 0 and self.state == "sent" else self.sent / max(1, self.size)

    def check_expiry(self):
        if not self.stopped and time.monotonic() - self.active > EXPIRES:
            self.stop("expired")

    def stop(self, why: str = "stopped"):
        """No more requests: the listening socket closes, and requests already running stop at their next chunk."""
        with self._lock:
            if self.stopped:
                return
            self.state = why
        threading.Thread(target=self._close, daemon=True).start()

    def _close(self):
        try:
            self._server.shutdown()
        finally:
            self._server.server_close()

    def wait_closed(self, timeout: float = 3.0) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False         # on Windows, reuse would let another program take the same port
    request_queue_size = 8

    def __init__(self, addr, handler):
        self.slots = threading.BoundedSemaphore(MAX_CLIENTS)
        super().__init__(addr, handler)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        TCPServer.server_bind(self)     # HTTPServer's own looks up the host's name, which can take seconds
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Hindsight"
    sys_version = ""
    timeout = 30

    def log_message(self, *_a):
        pass

    def do_GET(self):
        self._answer(True)

    def do_HEAD(self):
        self._answer(False)

    def _plain(self, code: int, extra: dict | None = None):
        body = f"{code}\n".encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if code >= 400:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _answer(self, body: bool):
        sh: Share = self.server.share
        if not _client_ok(self.client_address[0]):
            return self._plain(403)
        if sh.stopped:
            return self._plain(410)
        what = sh.route(self.path)
        if what is None:
            sh.asked_wrong()
            return self._plain(404)
        sh.touched(what)
        if what == "page":
            return self._send_bytes(_page(sh).encode("utf-8"), "text/html; charset=utf-8", body, {
                "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'",
                "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})
        if what == "thumb":
            try:
                with open(sh.thumb, "rb") as f:
                    data = f.read(4 << 20)
            except OSError:
                return self._plain(404)
            return self._send_bytes(data, "image/jpeg", body, {"X-Content-Type-Options": "nosniff"})
        self._send_file(sh, body)

    def _send_bytes(self, data: bytes, kind: str, body: bool, extra: dict):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(data)

    def _range(self, size: int):
        """(start, end inclusive, partial) from a single Range; None when it can't be met. Several ranges at once
        are answered with the whole file, which the standard allows."""
        h = (self.headers.get("Range") or "").strip()
        if not h.startswith("bytes=") or "," in h or size == 0:
            return 0, size - 1, False
        a, _, b = h[6:].strip().partition("-")
        try:
            if a == "":
                n = int(b)
                if n <= 0:
                    return None
                return max(0, size - n), size - 1, True
            start = int(a)
            end = int(b) if b else size - 1
        except ValueError:
            return 0, size - 1, False
        if start < 0 or start >= size or end < start:
            return None
        return start, min(end, size - 1), True

    def _send_file(self, sh: Share, body: bool):
        size = sh.size
        r = self._range(size)
        if r is None:
            return self._plain(416, {"Content-Range": f"bytes */{size}"})
        start, end, partial = r
        try:
            f = open(sh.path, "rb")
        except OSError:
            return self._plain(404)
        with f:
            n = max(0, end - start + 1)
            self.send_response(206 if partial else 200)
            self.send_header("Content-Type", mimetypes.guess_type(sh.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(n))
            self.send_header("Accept-Ranges", "bytes")
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Disposition", "attachment; filename=\"{}\"; filename*=UTF-8''{}".format(
                _ascii_name(sh.name), urllib.parse.quote(sh.name)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if not body:
                return
            f.seek(start)
            at = start
            while n > 0:
                if sh.stopped and sh.state != "sent":   # the code was closed: stop sending
                    self.close_connection = True
                    return
                chunk = f.read(min(CHUNK, n))
                if not chunk:
                    self.close_connection = True        # the file got shorter while sending
                    return
                try:
                    self.wfile.write(chunk)
                except OSError:
                    self.close_connection = True
                    return
                sh.got(at, len(chunk))
                at += len(chunk)
                n -= len(chunk)
        if size == 0:
            sh.got(0, 0)
            sh.stop("sent")


def _page(sh: Share) -> str:
    """The page the phone opens: the clip's picture, its name and size, one button."""
    e = html.escape
    img = '<img src="thumb.jpg" alt="">' if sh.thumb else ""
    return f"""<!doctype html><html lang="{e(tr("en"))}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(sh.name)} · Hindsight</title><style>
:root{{color-scheme:dark}}
body{{margin:0;background:#151517;color:#e6e6ea;font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
display:flex;min-height:100vh;align-items:center;justify-content:center}}
main{{width:min(92vw,440px);padding:24px;box-sizing:border-box}}
img{{width:100%;aspect-ratio:16/9;object-fit:cover;display:block;border-radius:10px;background:#111113}}
h1{{font-size:20px;font-weight:600;margin:16px 0 2px;overflow-wrap:anywhere}}
p{{color:#a0a0aa;margin:0 0 20px}}
a{{display:block;text-align:center;background:#ff7a3d;color:#17120f;text-decoration:none;font-weight:600;
padding:14px;border-radius:10px}}
small{{display:block;color:#8a8a94;margin-top:16px;font-size:14px}}
</style></head><body><main>{img}<h1>{e(sh.name)}</h1><p>{e(size_text(sh.size))}</p>
<a href="f/{e(urllib.parse.quote(sh.name))}" download="{e(sh.name)}">{e(tr("Download"))}</a>
<small>{e(tr("The link works once. On an iPhone the file goes to Files › Downloads: share it from there to put it in Photos."))}</small>
</main></body></html>"""


# ---------------------------------------------------------------- the dialog

class QrView(QWidget):
    """A QR code, dark on white with its quiet zone, each module a whole number of screen pixels (sharp)."""

    def __init__(self, side: int = 232):
        super().__init__()
        self.m: list[list[bool]] = []
        self.setFixedSize(side, side)
        self.setAccessibleName(tr("A QR code for the link"))

    def set_code(self, m: list[list[bool]]):
        self.m = m
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 10, 10)
        p.fillPath(path, QColor("white"))
        if not self.m:
            return
        dpr = self.devicePixelRatioF()
        n = len(self.m) + 8
        px = max(1, int(min(self.width(), self.height()) * dpr) // n)    # device pixels a module
        side = px * n
        ox = int((self.width() * dpr - side) / 2) + 4 * px
        oy = int((self.height() * dpr - side) / 2) + 4 * px
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.scale(1 / dpr, 1 / dpr)
        black = QColor("black")
        for y, row in enumerate(self.m):
            x = 0
            while x < len(row):
                if row[x]:
                    run = x
                    while run < len(row) and row[run]:
                        run += 1
                    p.fillRect(ox + x * px, oy + y * px, (run - x) * px, px, black)
                    x = run
                else:
                    x += 1


class PhoneDialog(QDialog):
    """The code for one clip, how far sending has got, and a choice of network when this PC is on more than one."""

    def __init__(self, parent, path: str, thumb: str = ""):
        super().__init__(parent, Qt.WindowType.Window | Qt.WindowType.WindowTitleHint | Qt.WindowType.WindowCloseButtonHint)
        self.path, self.thumb = path, thumb
        self.share: Share | None = None
        self.setWindowTitle(tr("Send to your phone"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(12)
        lay.addWidget(theme.label(tr("Send to your phone"), "Subtitle"))
        self.what = theme.label("", "Body", "dim")
        self.what.setWordWrap(True)
        lay.addWidget(self.what)
        mid = QHBoxLayout()
        mid.setSpacing(20)
        self.code = QrView()
        mid.addWidget(self.code, 0, Qt.AlignmentFlag.AlignTop)
        side = QVBoxLayout()
        side.setSpacing(10)
        how = theme.label(tr("Point your phone's camera at the code and open the link. The phone needs to be on the "
                             "same Wi-Fi as this PC."), "Body")
        how.setWordWrap(True)
        side.addWidget(how)
        self.net_row = QWidget()
        nr = QHBoxLayout(self.net_row)
        nr.setContentsMargins(0, 0, 0, 0)
        nr.setSpacing(8)
        nr.addWidget(theme.label(tr("Network"), "Body"))
        self.net = Combo()
        self.net.setAccessibleName(tr("Network"))
        self.net.activated.connect(lambda _i: self._start(self.net.currentData()))
        nr.addWidget(self.net, 1)
        side.addWidget(self.net_row)
        self.link = QLabel()
        self.link.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.link.setProperty("role", "Caption")
        self.link.setWordWrap(True)
        self.link.setToolTip(tr("Or type this into the phone's browser"))
        side.addWidget(self.link)
        side.addStretch(1)
        self.status = theme.label("", "Strong")
        self.status.setWordWrap(True)
        side.addWidget(self.status)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.bar.hide()
        side.addWidget(self.bar)
        mid.addLayout(side, 1)
        lay.addLayout(mid)
        note = theme.label(tr("Only on your local network: nothing goes through the internet. The link works once, and "
                              "only while this is open. The first time, Windows may ask whether Hindsight can use "
                              "private networks: allow it."), "Caption", "dim")
        note.setWordWrap(True)
        lay.addWidget(note)
        bottom = QHBoxLayout()
        self.again = button(tr("New code"), "ghost", "refresh")
        self.again.clicked.connect(lambda: self._start(self.net.currentData()))
        self.again.hide()
        bottom.addWidget(self.again)
        bottom.addStretch(1)
        done = accent_button(tr("Done"))
        done.clicked.connect(self.close)
        bottom.addWidget(done)
        lay.addLayout(bottom)
        self.setMinimumWidth(560)
        self._timer = QTimer(self, interval=200, timeout=self._poll)
        try:
            self.what.setText(f"{os.path.basename(path)} · {size_text(os.path.getsize(path))}")
        except OSError:
            self.what.setText(os.path.basename(path))
        addrs = local_addresses()
        names = address_names() if len(addrs) > 1 else {}
        for a in addrs:
            self.net.addItem(f"{a}  ·  {names[a]}" if names.get(a) else a, a)
        self.net_row.setVisible(len(addrs) > 1)
        if not addrs:
            self._say(tr("This PC isn't on a local network (Wi-Fi or a cable), so a phone can't reach it."), "bad")
        else:
            self._start(addrs[0])

    def _say(self, text: str, tint: str = ""):
        self.status.setText(text)
        self.status.setProperty("role", tint or None)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def _start(self, host: str | None):
        if not host:
            return
        if self.share is not None:
            self.share.stop()
        self.share = None
        self.again.hide()
        self.bar.hide()
        try:
            self.share = Share(self.path, host, self.thumb)
        except OSError as e:
            self.code.set_code([])
            self.link.setText("")
            self._say(tr("Couldn't open the link: {error}", error=e.strerror or str(e)), "bad")
            self.again.show()
            return
        self.code.set_code(qr.make(self.share.url))
        self.link.setText(self.share.url)
        self._last = None
        self._poll()
        self._timer.start()

    def _poll(self):
        sh = self.share
        if sh is None:
            return
        sh.check_expiry()
        st = (sh.state, int(sh.progress * 1000))
        if st == self._last:
            return
        self._last = st
        state, prog = st
        if state == "waiting":
            self._say(tr("Waiting for your phone…"))
        elif state == "opened":
            self._say(tr("Your phone opened the page"))
        elif state == "sending":
            self._say(tr("Sending… {percent} %", percent=prog // 10))
            self.bar.show()
            self.bar.setValue(prog)
        elif state == "sent":
            self.bar.setValue(1000)
            self.bar.show()
            self._say(tr("Sent to your phone"), "good")
            self.code.set_code([])
            self._timer.stop()
        elif state == "expired":
            self._say(tr("This code has expired."), "warn")
            self.code.set_code([])
            self.again.show()
            self._timer.stop()
        elif state == "refused":
            self._say(tr("Stopped: something on the network kept asking for the wrong link."), "warn")
            self.code.set_code([])
            self.again.show()
            self._timer.stop()

    def closeEvent(self, e):
        self._timer.stop()
        if self.share is not None:
            self.share.stop()
        super().closeEvent(e)


_open: PhoneDialog | None = None


def send(parent, path: str, thumb: str = "") -> PhoneDialog:
    """One code at a time: a new clip closes the code for the one before."""
    global _open
    if _open is not None:
        try:
            _open.close()
        except RuntimeError:
            pass
    d = _open = PhoneDialog(parent, path, thumb)
    d.destroyed.connect(lambda *_: globals().__setitem__("_open", None) if _open is d else None)
    d.show()
    return d
