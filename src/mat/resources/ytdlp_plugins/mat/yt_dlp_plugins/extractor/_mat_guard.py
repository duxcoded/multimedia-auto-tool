"""Network guard of the page plugin (``mat_page.py``): where the process may connect, and how often.

yt-dlp has no hook for redirects, so an audit hook of Python looks at every connection
(``socket.connect``: the real address), at every request (``http.client.send``: the host it is for,
the only place where it can be seen behind a proxy) and at every program that is started.

The leading underscore keeps yt-dlp from loading this file as a plugin. It imports nothing of yt-dlp.
"""

import http.client
import ipaddress
import re
import socket
import subprocess
import sys
import threading
from urllib.parse import urlsplit

# ---- addresses -------------------------------------------------------------------------------

# Not on the internet, or able to carry such an address inside (6to4, Teredo, NAT64 ...).
_CLOSED_NETS = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/24", "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15",
    "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
    "2001::/23", "2001:db8::/32", "2002::/16", "3fff::/20",
)]
_UNICAST6 = ipaddress.ip_network("2000::/3")
_VPN_NAMES = ipaddress.ip_network("198.18.0.0/15")  # some VPN clients answer every name with such an address
_NUMBER_LABEL = re.compile(r"0x[0-9a-f]*|[0-9]+", re.I)
_INSIDE_ENDINGS = (".localhost", ".local", ".lan", ".home.arpa", ".internal")


def _ip(host):
    try:
        return ipaddress.ip_address((host or "").split("%")[0])
    except ValueError:
        return None


def is_ip(host):
    return _ip(host) is not None


def public_address(text):
    """True for an address of the public internet. Raises ``ValueError`` when *text* is no address."""
    ip = ipaddress.ip_address(text.split("%")[0])
    if (ip.version == 6 and ip not in _UNICAST6) or not ip.is_global or ip.is_multicast:
        return False
    return not any(ip.version == net.version and ip in net for net in _CLOSED_NETS)


def ascii_host(host):
    """The host as it goes on the wire, or ``None``. Full-width digits and dots become plain here."""
    host = (host or "").strip("[]").rstrip(".")
    if ":" in host:
        return host.lower()
    if len(host) > 253:
        return None  # no name is that long, and encoding it takes long
    try:
        return host.encode("idna").decode("ascii").lower() or None
    except UnicodeError:
        return None


def odd_host(host):
    """``2130706434``, ``0x7f.1``, ``127.1``: some resolvers read an address there. No real name ends in a number."""
    host = (host or "").strip("[]").rstrip(".")
    return not is_ip(host) and bool(_NUMBER_LABEL.fullmatch(host.rpartition(".")[2]))


def inside_name(host):
    return "." not in host or host.endswith(_INSIDE_ENDINGS)


def leads_inside(host):
    """Decided from the spelling alone, without DNS."""
    if odd_host(host):
        return True
    return not public_address(host) if is_ip(host) else inside_name(host)


# ---- how many requests -----------------------------------------------------------------------


class Blocked(OSError):
    """The guard refused a connection, a request or a program."""


class Spent(OSError):
    """No requests left."""


class Budget:
    """Request lines sent, redirects included. ``CONNECT`` lines do not count.

    *home* is the machine of the page; every other machine gets at most *per_host*. *reserve* requests
    are kept back until :meth:`release`.
    """

    def __init__(self, total, per_host, home, reserve=0):
        self.total, self.per_host, self.home, self.reserve = total, per_host, home, reserve
        self.used, self.hosts, self.hit = 0, {}, False
        self._lock = threading.Lock()

    def take(self, host):
        with self._lock:
            mine = self.hosts.get(host, 0)
            if self.used >= self.total - self.reserve or (host != self.home and mine >= self.per_host):
                self.hit = True
                raise Spent("no requests left")
            self.used += 1
            self.hosts[host] = mine + 1

    def release(self):
        self.reserve = 0


# ---- the guard -------------------------------------------------------------------------------

_PORTS = {"http": 80, "https": 443, "socks4": 1080, "socks4a": 1080, "socks5": 1080, "socks5h": 1080}
_PROGRAMS = {"ffmpeg", "ffprobe", "deno"}
# subprocess on Linux raises the second one after the first, for the same program: each is judged for itself
_PROGRAM_EVENTS = ("subprocess.Popen", "os.posix_spawn")
_STARTERS = ("os.system", "os.exec", "os.fork", "os.forkpty", "os.spawn", "os.startfile", "pty.spawn")
_HOST_LINE = re.compile(rb"\r\nHost:[ \t]*([^\r\n]{1,300})", re.I)
_LINK_INPUT = re.compile(r"(?!file:)[a-z][a-z0-9+,.-]+:", re.I)  # "tcp:host:1" is a link too; "C:\..." is not
_LINK_IN_LINE = re.compile(r'(?:^|\s)-i\s+"?[^"\s]*://')
_TEST_ADDRESS = "192.0.2.1"  # reserved for documentation: nothing answers there


class Guard:
    """One per process (class attributes): an audit hook cannot be removed again."""

    on = installed = False
    egress = False  # every connection goes to the proxy, which has its own rules; no DNS in here
    typed = False  # the link comes from the person, not from a page
    proxied = False
    strict = False  # the page itself is being opened
    pin = False  # yt-dlp opens the page itself: look at the address behind each request to it
    page = (None, None)  # host, port
    proxies = frozenset()  # (address, port)
    own = frozenset()  # (address, port or None = any): the machine of this network that the person typed
    blocked = []
    budget = None
    local = threading.local()  # .worker: a thread of the plugin; .hops: requests left for this link

    @classmethod
    def start(cls, page, proxies, *, egress, typed):
        """Call before anything is opened. No DNS in here: :meth:`resolve` runs in a thread with a deadline."""
        p = urlsplit(page)
        cls.page = (ascii_host(p.hostname), p.port or _PORTS[p.scheme.lower()])
        cls.egress, cls.typed = egress, typed
        cls.blocked, cls.own, cls.proxies, cls.budget = [], frozenset(), frozenset(), None
        links = [v for k, v in (proxies or {}).items() if k != "no" and v and v != "__noproxy__"]
        cls._links = [v if "://" in v else "http://" + v for v in links]
        cls.proxied, cls.on = bool(cls._links), True
        if not cls.installed:
            cls.installed = True
            sys.addaudithook(cls.hook)

    @classmethod
    def resolve(cls):
        found = set()
        for link in cls._links:
            p = urlsplit(link)
            if p.hostname:  # getaddrinfo(None) would answer with this computer
                port = p.port or _PORTS.get(p.scheme.lower(), 80)
                found.update((i[4][0], port) for i in socket.getaddrinfo(p.hostname, port, type=socket.SOCK_STREAM))
        cls.proxies = frozenset(found)
        if cls.egress or not cls.typed:
            return
        host, port = cls.page
        try:
            mine = {i[4][0] for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
        except OSError:
            return
        if mine and not any(public_address(a) or cls._vpn_name(a) for a in mine):
            # a machine of this network, typed by the person: that machine only; on this computer that port only
            cls.own = frozenset((a, port if _ip(a).is_loopback else None) for a in mine)

    @staticmethod
    def _vpn_name(address):
        ip = _ip(address)
        return ip is not None and ip.version == 4 and ip in _VPN_NAMES

    # -- decisions ------------------------------------------------------------------------------

    @classmethod
    def refuse(cls, what):
        cls.blocked.append(str(what)[:200])
        raise Blocked(f"MATPICK blocked: {what}")

    @classmethod
    def _is_own(cls, address, port):
        return (address, port) in cls.own or (address, None) in cls.own

    @classmethod
    def address_ok(cls, address, port):
        """The address of a connection, just before it is made."""
        if (address, port) in cls.proxies or cls._is_own(address, port):
            return True
        if cls.egress or (cls.strict and cls.own):  # a page that was inside may not move outside meanwhile
            return False
        try:
            return public_address(address) or cls._vpn_name(address)
        except ValueError:
            return False

    @classmethod
    def target_ok(cls, host, port):
        """The host a request is for."""
        if not host or odd_host(host):
            return False
        if cls.own and host == cls.page[0]:
            return port == cls.page[1] or not all(p for _a, p in cls.own)
        if is_ip(host):
            return public_address(host)
        if cls.egress:
            return True
        if inside_name(host):
            return False
        if cls.proxied:
            try:
                return all(public_address(i[4][0]) or cls._vpn_name(i[4][0]) for i in socket.getaddrinfo(host, None))
            except OSError:
                return True  # only the proxy knows this name
        return True  # address_ok() sees where it leads

    @classmethod
    def _still_there(cls, connection):
        """A typed machine of this network: the page must come from it, not from where its name leads now."""
        peer = connection.sock.getpeername()[:2]
        return cls._is_own(*peer) or tuple(peer) in cls.proxies

    # -- the hook -------------------------------------------------------------------------------

    @classmethod
    def hook(cls, event, args):
        if not cls.on:
            return
        if event == "socket.connect":
            where = args[1]
            if isinstance(where, tuple) and not cls.address_ok(where[0], where[1]):
                cls.refuse(where[0])
        elif event == "http.client.send":
            if isinstance(args[1], (bytes, bytearray)):
                cls._request(args[0], bytes(args[1]))
        elif event in _PROGRAM_EVENTS:
            cls._program(args[0], args[1])
        elif event in _STARTERS:
            cls.refuse(event)

    @classmethod
    def _request(cls, connection, data):
        line = data[:data.find(b"\r\n")].split(b" ")
        if len(line) != 3 or not line[2].startswith(b"HTTP/"):
            return  # a body
        word, scheme = line[1].decode("latin-1"), "http"
        if line[0] == b"CONNECT":
            where, scheme = "//" + word, "https"
        elif word and word[0] not in "/*":  # to a proxy: a whole link, or nothing that is known here
            where, scheme = word, word.partition(":")[0].lower()
        else:  # a path; another link in it ("/player?url=https://...") is only text
            m = _HOST_LINE.search(data)
            where = "//" + m.group(1).decode("latin-1") if m else ""
            if hasattr(getattr(connection, "sock", None), "getpeercert"):
                scheme = "https"
        try:
            p = urlsplit(where)
            host, port = ascii_host(p.hostname), p.port or _PORTS.get(scheme, 80)
            ok = cls.target_ok(host, port)
            if ok and cls.pin and cls.own and host == cls.page[0]:
                ok = cls._still_there(connection)
        except ValueError:
            ok = False
        if not ok:
            cls.refuse(where[:120].partition("?")[0].rpartition("@")[2])
        if line[0] != b"CONNECT":
            cls._count(host)

    @classmethod
    def _count(cls, host):
        if cls.budget is not None:
            hops = getattr(cls.local, "hops", None)
            if hops is not None:
                if hops <= 0:
                    raise Spent("too many redirects")
                cls.local.hops = hops - 1
            cls.budget.take(host)
        elif getattr(cls.local, "worker", False):
            raise Spent("the plugin has already answered")  # a late thread

    @classmethod
    def _program(cls, executable, words):
        line = ""
        if isinstance(words, (str, bytes)):  # Windows: the command line
            line = words if isinstance(words, str) else words.decode("utf-8", "replace")
            words = [a or b for a, b in re.findall(r'"([^"]*)"|(\S+)', line)]
        text = lambda w: w.decode("utf-8", "replace") if isinstance(w, bytes) else str(w)
        words = [text(w) for w in words]
        name = re.split(r"[\\/]", text(executable or (words or [""])[0]))[-1].lower().removesuffix(".exe")
        if name not in _PROGRAMS:
            cls.refuse(f"program {name[:40]}")
        if name == "deno":
            return
        inputs = words[1:] if name == "ffprobe" else [b for a, b in zip(words, words[1:]) if a == "-i"]
        if _LINK_IN_LINE.search(line) or any("://" in w or _LINK_INPUT.match(w) for w in inputs):
            cls.refuse(f"{name} would open the link itself")

    # -- proof ----------------------------------------------------------------------------------

    @classmethod
    def proven(cls):
        """yt-dlp updates by itself: see that the guard still stops what it must, before anything is opened."""
        def connect():
            with socket.socket() as s:
                s.settimeout(0.2)
                s.connect((_TEST_ADDRESS, 9))

        def request():
            c = http.client.HTTPConnection(_TEST_ADDRESS)
            c.sock = _Sink()
            c.request("GET", "/")

        def program():
            subprocess.Popen(["mat-no-such-program"]).kill()

        for attempt in (connect, request, program):
            try:
                attempt()
                return False
            except Blocked:
                continue
            except OSError:
                return False
        cls.blocked.clear()
        return True


class _Sink:
    def sendall(self, _data):
        pass

    def close(self):
        pass
