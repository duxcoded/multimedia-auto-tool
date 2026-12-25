"""Local web servers and yt-dlp runs for the tests of the page plugin.

Every test gets a :class:`Site`: the same free port on three addresses of this computer. Its log says what each
address was asked for, and that log is what the tests judge by. No test uses the internet.

    127.0.0.1   the page of a link that was typed (``typed``), as somebody's own computer
    127.0.0.2   the private network (``inside``), also under the name ``inside.test``
    127.0.0.9   the internet (``public``): the test plugin next to this file declares it so; also ``film.test``

yt-dlp takes seconds to start, so :func:`together` runs the bodies of all selected tests of a file at the same time.
"""

from __future__ import annotations

import ctypes
import functools
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from mat.core import engines, trust

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
# another copy of the plugins, to see which tests notice that a part is missing
PLUGINS = Path(os.environ.get("MAT_TEST_PLUGINS") or ROOT / "src" / "mat" / "resources" / "ytdlp_plugins")
YTDLP, FFMPEG, FFPROBE, DENO = (engines.find(n) for n in ("yt-dlp", "ffmpeg", "ffprobe", "deno"))
READY = bool(sys.platform == "win32" and YTDLP and FFMPEG and FFPROBE)
TYPED, INSIDE, PUBLIC = "127.0.0.1", "127.0.0.2", "127.0.0.9"
DNS = {"film.test": [PUBLIC], "cdn.film.test": [PUBLIC], "other.test": [PUBLIC], "inside.test": [INSIDE], "nas.test": [INSIDE],
       "mixed.test": [INSIDE, PUBLIC], "moves-out.test": [[INSIDE], [PUBLIC]], "moves-in.test": [[PUBLIC], [INSIDE]]}
HLS, DASH = "application/vnd.apple.mpegurl", "application/dash+xml"
WAIT = 170.0  # seconds for one run; far more than it takes, for a busy computer

_environment = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}  # tests change it meanwhile
temp_root: Path | None = None  # where the runs get their TEMP: a folder of pytest, which clears it away itself
_slots = threading.Semaphore(int(os.environ.get("MAT_TEST_RUNS") or min(10, max(2, (os.cpu_count() or 4) - 2))))


# ---- the web ---------------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    site: Site

    def log_message(self, *args) -> None:
        pass

    def _note(self) -> None:
        self.site.log.append({"at": self.connection.getsockname()[0], "how": self.command, "path": self.path,
                              **{k.lower(): v for k, v in self.headers.items()}})

    def do_CONNECT(self) -> None:
        self._note()
        self.send_error(405)

    def do_GET(self) -> None:
        self._note()
        path, _, self.query = re.sub(r"^https?://[^/]+", "", self.path).partition("?")
        answer = self.site.routes.get(path)
        with self.site.lock:
            self.turn = self.site.turns[path] = self.site.turns.get(path, 0) + 1
        try:
            if callable(answer):
                answer = answer(self)
            if answer is None:
                return
            self.reply(*answer)
        except OSError:
            self.close_connection = True

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.do_GET()

    def reply(self, body: bytes | str, kind: str = "text/html", status: int = 200, headers: dict | None = None) -> None:
        body = body.encode() if isinstance(body, str) else body
        headers, total = dict(headers or {}), len(body)
        m = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
        if m and status == 200 and kind != "text/html":
            start, end = int(m[1]), min(int(m[2] or total - 1), total - 1)
            body, status = body[start:end + 1], 206
            headers["Content-Range"] = f"bytes {start}-{end}/{total}"
        self.send_response(status)
        for k, v in {"Content-Type": kind, "Content-Length": str(len(body)), **headers}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def drip(self, head: bytes, block: bytes, every: float = 0.4, seconds: float = 60) -> None:
        """Send *head*, then *block* again and again, slowly."""
        self.close_connection = True
        self.wfile.write(head)
        end = time.monotonic() + seconds
        while time.monotonic() < end and not self.site.closed:
            self.wfile.write(block)
            self.wfile.flush()
            time.sleep(every)

    def flood(self, kind: str, head: bytes, block: bytes, limit: int = 4 << 30) -> None:
        """An answer that does not end."""
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(head)
        block *= max(1, (1 << 20) // len(block))
        for _ in range(limit // len(block)):
            if self.site.closed:
                return
            self.wfile.write(block)


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 128
    allow_reuse_address = False

    def handle_error(self, request, client_address) -> None:
        pass  # a client that went away


class Site:
    def __init__(self, tls: bool = False) -> None:
        self.routes, self.turns, self.log, self.lock, self.closed = {}, {}, [], threading.Lock(), False
        handler = type("Handler", (_Handler,), {"site": self})
        for _attempt in range(50):
            self.servers = []
            try:
                self.servers.append(_Server((TYPED, 0), handler))
                self.port = self.servers[0].server_address[1]
                self.servers += [_Server((a, self.port), handler) for a in (INSIDE, PUBLIC)]
                break
            except OSError:
                for s in self.servers:
                    s.server_close()
        else:
            raise RuntimeError("no free port")
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(HERE.parent / "tls" / "good.pem")
            for s in self.servers:
                s.socket = context.wrap_socket(s.socket, server_side=True, do_handshake_on_connect=False)
        self.scheme = "https" if tls else "http"
        for s in self.servers:
            threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()

    def __enter__(self) -> Site:
        return self

    def __exit__(self, *exc) -> None:
        self.closed = True
        for s in self.servers:
            threading.Thread(target=lambda s=s: (s.shutdown(), s.server_close()), daemon=True).start()

    def url(self, path: str = "/", host: str = "film.test") -> str:
        return f"{self.scheme}://{host}:{self.port}{path}"

    def at(self, address: str) -> list[dict]:
        return [x for x in self.log if x["at"] == address]

    def paths(self, address: str | None = None) -> list[str]:
        return [x["path"] for x in self.log if address in (None, x["at"])]

    def set(self, path: str, body, kind: str = "text/html", **more) -> str:
        self.routes[path] = body if callable(body) else (lambda h: (body, kind, more.get("status", 200), more.get("headers")))
        return path

    def moved(self, path: str, to: str) -> str:
        return self.set(path, "", status=302, headers={"Location": to})

    def files(self, folder: Path, prefix: str = "/") -> None:
        kinds = {".m3u8": HLS, ".mpd": DASH, ".mp4": "video/mp4", ".webm": "video/webm", ".ts": "video/mp2t",
                 ".m4s": "video/mp4"}
        for f in folder.iterdir():
            self.set(prefix + f.name, f.read_bytes(), kinds.get(f.suffix, "application/octet-stream"))


class Proxy:
    """A forward proxy without any rule of its own, as a VPN client or a debugging tool runs one. *late*: it closes each
    connection that many seconds after its answer, and does not say so before."""

    def __init__(self, names: dict[str, str] | None = None, late: float = 0) -> None:
        self.log: list[str] = []
        names = {"film.test": PUBLIC, "other.test": PUBLIC, "inside.test": INSIDE, "nas.test": INSIDE, **(names or {})}
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                pass

            def _reach(self, host: str, port: int) -> socket.socket:
                return socket.create_connection((names.get(host, host), port), 10)

            def do_CONNECT(self) -> None:
                proxy.log.append("CONNECT " + self.path)
                host, _, port = self.path.rpartition(":")
                self.close_connection = True
                try:
                    far = self._reach(host.strip("[]"), int(port))
                except OSError:
                    self.send_error(502)
                    return
                self.send_response(200)
                self.end_headers()
                threading.Thread(target=self._pump, args=(far, self.connection), daemon=True).start()
                self._pump(self.connection, far)

            @staticmethod
            def _pump(a: socket.socket, b: socket.socket) -> None:
                try:
                    while data := a.recv(65536):
                        b.sendall(data)
                except OSError:
                    pass
                for s in (a, b):
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

            def do_GET(self) -> None:
                proxy.log.append(self.path)
                self.close_connection = True
                p = urlsplit(self.path)
                try:
                    far = self._reach(p.hostname, p.port or 80)
                except (OSError, TypeError):
                    self.send_error(502)
                    return
                head = f"GET {p.path or '/'}{'?' + p.query if p.query else ''} HTTP/1.1\r\n"
                head += "".join(f"{k}: {v}\r\n" for k, v in self.headers.items() if k.lower() != "connection")
                far.sendall((head + "Connection: close\r\n\r\n").encode("latin-1"))
                said = bool(late)
                try:
                    while data := far.recv(65536):
                        self.wfile.write(data if said else data.replace(b"\r\n", b"\r\nConnection: close\r\n", 1))
                        said = True
                except OSError:
                    pass
                far.close()
                self.wfile.flush()
                time.sleep(late)

        self.server = _Server((TYPED, 0), Handler)
        self.url = f"http://{TYPED}:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()

    def __enter__(self) -> Proxy:
        return self

    def __exit__(self, *exc) -> None:
        threading.Thread(target=lambda: (self.server.shutdown(), self.server.server_close()), daemon=True).start()


# ---- pages -----------------------------------------------------------------------------------


def page(*body: str, title: str = "Sample") -> str:
    return f"<!doctype html><html><head><title>{title}</title></head><body>{''.join(body)}</body></html>"


def video(*links: str) -> str:
    return "".join(f'<video controls src="{u}"></video>' for u in links)


def frames(*links: str) -> str:
    return "".join(f'<iframe src="{u}" allowfullscreen></iframe>' for u in links)


def sample(name: str, **words: str) -> str:
    """A page of the folder of this file, with ``{{word}}`` replaced."""
    text = (HERE / f"{name}.html").read_text("utf-8")
    for k, v in words.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def hls(*segments: str, length: float = 4.0, end: bool = True) -> str:
    return ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:10\n" + ("#EXT-X-PLAYLIST-TYPE:VOD\n" if end else "")
            + "".join(f"#EXTINF:{length},\n{s}\n" for s in segments) + ("#EXT-X-ENDLIST\n" if end else ""))


# ---- running yt-dlp --------------------------------------------------------------------------


@dataclass
class Run:
    code: int | None  # None: had to be stopped
    out: str
    err: str
    seconds: float
    peak: int  # MB, all processes of the run together
    files: list[Path] = field(default_factory=list)
    after: float = 0.0  # seconds between the first error line and the end of the process
    temp: Path | None = None  # its TEMP

    @property
    def data(self) -> dict:
        return json.loads(self.out)

    @property
    def picks(self) -> list[dict]:
        return [e["mat_pick"] for e in self.data["entries"]]

    @property
    def stats(self) -> dict:
        return self.data["mat_scan"]

    @property
    def why(self) -> str:
        """The code of the plugin, "" when it reported none."""
        m = re.search(r"^ERROR: \[[^\]]+\].*?MATPICK ([a-z]+):", self.err, re.M)
        return m[1] if m else ""

    def __str__(self) -> str:
        return f"code {self.code}, {self.seconds:.1f} s, {self.peak} MB\nOUT {self.out[-600:]}\nERR {self.err[-1500:]}"


class _Job:
    """All processes of one run: memory they took together, and an end for all of them."""

    class _Limits(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", ctypes.c_uint32), ("set", ctypes.c_size_t * 2),
                    ("count", ctypes.c_uint32), ("affinity", ctypes.c_size_t), ("classes", ctypes.c_uint32 * 2),
                    ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    def __init__(self, limit_mb: int) -> None:
        self.api = k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = ctypes.c_void_p
        self.job = ctypes.c_void_p(k.CreateJobObjectW(None, None))
        self.info = self._Limits()
        self.info.flags, self.info.memory[1] = 0x2000 | 0x200, limit_mb << 20  # ends with this handle; memory of the job
        assert k.SetInformationJobObject(self.job, 9, ctypes.byref(self.info), ctypes.sizeof(self.info))

    def add(self, process: subprocess.Popen) -> None:
        self.api.AssignProcessToJobObject(self.job, ctypes.c_void_p(int(process._handle)))

    def close(self) -> int:
        self.api.QueryInformationJobObject(self.job, 9, ctypes.byref(self.info), ctypes.sizeof(self.info), None)
        self.api.TerminateJobObject(self.job, 9)
        self.api.CloseHandle(self.job)
        return self.info.memory[3] >> 20


@functools.cache
def _tools() -> _Job:
    return _Job(4096)


def tool(*args, folder: Path | None = None) -> bytes:
    """Output of ffmpeg or ffprobe. It ends together with pytest, also when that is interrupted."""
    with subprocess.Popen([str(a) for a in args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, cwd=folder,
                          creationflags=subprocess.CREATE_NO_WINDOW) as p:
        _tools().add(p)
        out, err = p.communicate()
    if p.returncode:
        raise RuntimeError(f"{args[0]}: {err.decode('utf-8', 'replace')[-600:]}")
    return out


def run(args: list, lab: dict | None = None, env: dict | None = None, wait: float = WAIT, limit_mb: int = 1024,
        stop: threading.Event | None = None, after_stop: float = 0.5) -> Run:
    """Runs a program with a TEMP of its own: yt-dlp.exe unpacks itself there, 29 MB that stay when it is stopped."""
    settings = {"dns": DNS, "public": [PUBLIC], **(lab or {})}
    temp = Path(tempfile.mkdtemp(prefix="temp", dir=temp_root))
    variables = {k: v for k, v in _environment.items() if k.upper() not in ("TEMP", "TMP", "TMPDIR")}
    variables |= {"TEMP": str(temp), "TMP": str(temp), "PAGE_LAB": json.dumps(settings), "PYTHONIOENCODING": "utf-8", **(env or {})}
    with _slots:
        job, start = _Job(limit_mb), time.monotonic()
        p = subprocess.Popen([str(a) for a in args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=variables,
                             stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        job.add(p)
        got, failed = [[], []], []

        def listen(pipe, lines: list) -> None:
            for line in pipe:
                if pipe is p.stderr and line.startswith(b"ERROR:"):
                    failed.append(time.monotonic())
                lines.append(line)

        ears = [threading.Thread(target=listen, args=x, daemon=True) for x in zip((p.stdout, p.stderr), got)]
        for t in ears:
            t.start()
        try:
            if stop and stop.wait(wait):
                wait = after_stop
            code = p.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            code = None
        end, peak = time.monotonic(), job.close()
        for t in ears:
            t.join(10)
    out, err = (b"".join(x).decode("utf-8", "replace").replace("\r\n", "\n") for x in got)
    files = [Path(x[5:]) for x in out.splitlines() if x.startswith("FILE|")]
    return Run(code, out, err, end - start, peak, files, end - failed[0] if failed else 0.0, temp)


def engine(*extra) -> list:
    return [YTDLP, *trust.YTDLP_ARGS, "--ignore-config", "--no-warnings", "--no-colors", "--encoding", "utf-8", "--js-runtimes",
            f"deno:{DENO}", "--plugin-dirs", HERE / "plugins", "--plugin-dirs", PLUGINS, "--ffmpeg-location", FFMPEG.parent, *extra]


def saving(folder: Path, *extra, items: str | None = "1") -> list:
    return ["-P", folder, "-o", "%(id)s-%(playlist_index|0)s.%(ext)s", "-f", "bv*+ba/b", "--merge-output-format", "mp4", "--no-progress",
            "--retries", "0", "--fragment-retries", "0", "--abort-on-unavailable-fragments", "--no-part",
            "--print", "after_move:FILE|%(filepath)s", *(["--playlist-items", items] if items else []), *extra]


def plugin(what: str, link: str, *extra, key: str = "", args: str = "", code: str = "", mine: str = "", **more) -> Run:
    """One run of ``matpick:``. *args* is added to the arguments of the plugin, *mine* is its run code (else a random one),
    *code* another one for the link."""
    mine = mine or secrets.token_hex(16)
    return run([*engine("--extractor-args", f"matpage:run={mine}{args}"), *extra, "--",
                f"matpick:{code or mine}:{what}:{key + ':' if key else ''}{link}"], **more)


def scan(link: str, *extra, **more) -> Run:
    return plugin("scan", link, "-J", "--flat-playlist", *extra, **more)


def get(key: str, link: str, folder: Path, *extra, **more) -> Run:
    return plugin("get", link, *saving(folder), *extra, key=key, **more)


def own(key: str, link: str, folder: Path, *extra, items: str | None = "1", **more) -> Run:
    return plugin("own", link, *saving(folder, items=items), *extra, key=key, **more)


def generic(link: str, want: str, folder: Path, *extra, items: str = "1", **more) -> Run:
    return plugin("gen", link, *saving(folder, items=items), *extra, args=f";want={want}" + more.pop("args", ""), **more)


def first(*args: str, **more) -> Run:
    """The first pass of the app: the plain link. With several links one line comes out for each."""
    extra, links = [a for a in args if a.startswith("-")], [a for a in args if not a.startswith("-")]
    return run([*engine("-J", "--no-playlist"), *extra, "--", *links], **more)


def digest(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:12]


def own_key(extractor: str, link: str) -> str:
    d = digest("embed", extractor, link)
    return f"v1-{d}-{d}-x-0-"


def mark(first_pass: dict) -> str:
    """What the app remembers of the first pass for the generic download."""
    videos = first_pass["entries"] if first_pass.get("entries") else [first_pass]
    n = min(len(videos), 20)
    length = first_pass.get("duration") if len(videos) == 1 and "entries" not in first_pass else None
    return f"{digest('gen', *(str(v.get('id') or v.get('url') or '') for v in videos[:n]))}-{n}-{round(length * 1000) if length else ''}"


def master(heights, sounds: int = 0, *, where: str = "/q{}.m3u8", sound: str = "/s{}.m3u8", codecs: bool = True) -> str:
    """A main playlist: one stream for each height, all with the same *sounds* apart."""
    text = "#EXTM3U\n" + "".join(f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="n{i}",LANGUAGE="l{i}",DEFAULT={"NO" if i else "YES"},'
                                 f'URI="{sound.format(i)}"\n' for i in range(sounds))
    more = (',CODECS="avc1.42c00c,mp4a.40.2"' if codecs else "") + (',AUDIO="a"' if sounds else "")
    return text + "".join(f"#EXT-X-STREAM-INF:BANDWIDTH={h * 1000},RESOLUTION={h * 16 // 9}x{h}{more}\n{where.format(h)}\n" for h in heights)


def mediasite(site: Site, video: str, host: str = "film.test", videos: int = 0) -> str:
    """A server that a dedicated extractor accepts under any name, so the owner of a page controls all its answers.
    Returns the link of one video, or with *videos* of a list."""
    number = "0123456789abcdef0123456789abcdef"
    site.set(f"/Mediasite/Play/{number}", '<html><title>Lecture</title><div id="ServicePath">/Mediasite/PlayerService/'
             f'PlayerService.svc/json</div><div id="PresentationId">{number}</div></html>')
    presentation = {"Title": "Lecture", "Duration": 24000, "UnixTime": 1700000000000, "Streams": [
        {"StreamType": 0, "VideoUrls": [{"Location": video, "MimeType": "video/mp4", "MediaType": "Dash" if ".mpd" in video else "MP4"}]}]}
    site.set("/Mediasite/PlayerService/PlayerService.svc/json/GetPlayerOptions",
             json.dumps({"d": {"Presentation": presentation}}), "application/json")
    if not videos:
        return site.url(f"/Mediasite/Play/{number}", host)
    site.set(f"/Mediasite/Catalog/Full/{number}", "<html><title>Catalog</title></html>")
    site.catalog = videos
    items = lambda h: (json.dumps({"PresentationDetailsList": [{"Id": f"{i:032x}"} for i in range(site.catalog)]}), "application/json")
    site.set("/Mediasite/Catalog/Data/GetPresentationsForFolder", items)
    for i in range(videos):
        site.routes[f"/Mediasite/Play/{i:032x}"] = site.routes[f"/Mediasite/Play/{number}"]
    return site.url(f"/Mediasite/Catalog/Full/{number}", host)


# ---- films -----------------------------------------------------------------------------------


def ffmpeg(*args, folder: Path) -> None:
    """Runs in *folder*: the DASH writer puts its segments into the current folder."""
    tool(FFMPEG, "-v", "error", "-y", *args, folder=folder)


def make_films(folder: Path) -> Path:
    """Two short films in every form a page may offer. ``film`` is 24 s, ``ad`` 6 s."""
    folder.mkdir(parents=True, exist_ok=True)
    film, ad = folder / "film.mp4", folder / "ad.mp4"
    code = ["-c:v", "libx264", "-preset", "ultrafast", "-g", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "48k", "-movflags", "+faststart"]
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=24", "-f", "lavfi", "-i", "sine=440:d=24", *code, film, folder=folder)
    ffmpeg("-f", "lavfi", "-i", "smptebars=s=160x90:r=10:d=6", "-f", "lavfi", "-i", "sine=880:d=6", *code, ad, folder=folder)
    cut = ["-hls_time", "4", "-hls_playlist_type", "vod", "-hls_list_size", "0"]
    jobs = [
        ["-i", film, "-c", "copy", *cut, "-hls_segment_filename", folder / "film%d.ts", folder / "film.m3u8"],
        ["-i", ad, "-c", "copy", *cut, "-hls_segment_filename", folder / "ad%d.ts", folder / "ad.m3u8"],
        ["-i", film, "-an", "-c", "copy", *cut, "-hls_segment_filename", folder / "mute%d.ts", folder / "mute.m3u8"],
        ["-i", film, "-vn", "-c", "copy", *cut, "-hls_segment_filename", folder / "sound%d.ts", folder / "sound.m3u8"],
        ["-i", film, "-an", "-vf", "scale=160:90", *code[:8], *cut, "-hls_segment_filename", folder / "small%d.ts", folder / "small.m3u8"],
        ["-i", film, "-c", "copy", "-f", "dash", "-seg_duration", "4", "-init_seg_name", "init$RepresentationID$.m4s",
         "-media_seg_name", "part$RepresentationID$-$Number$.m4s", "film.mpd"],
        ["-i", film, "-t", "6", "-c:v", "libvpx", "-b:v", "300k", "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus", folder / "film.webm"],
    ]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda a: ffmpeg(*a, folder=folder), jobs))
    return folder


def probe(path: Path) -> dict:
    return json.loads(tool(FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json", path))


def length(path: Path) -> float:
    return float(probe(path)["format"]["duration"])


def kinds(path: Path) -> set[str]:
    return {s["codec_type"] for s in probe(path)["streams"]}


@functools.lru_cache(maxsize=None)
def picture(path: Path) -> str:
    """Digest of every picture of the film, decoded: equal only when each one is the same."""
    out = tool(FFMPEG, "-v", "error", "-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-f", "framehash", "-hash", "md5", "-").decode()
    lines = [x.rpartition(",")[2].strip() for x in out.splitlines() if x and x[0] != "#"]
    return f"{len(lines)}:{hashlib.md5(''.join(lines).encode()).hexdigest()}"


# ---- all tests of a file at once -------------------------------------------------------------


def together(test):
    """Mark a test whose body may run beside the others. It takes ``tmp`` (a folder of its own) and its parameters."""
    test.together = True

    @functools.wraps(test)
    def show(outcome, **_params):
        outcome()
    show.__signature__ = _signature(test)
    show.body = test
    return show


def _signature(test):
    import inspect

    sig = inspect.signature(test)
    keep = [p for p in sig.parameters.values() if p.name not in ("tmp", "films")]
    return sig.replace(parameters=[inspect.Parameter("outcome", inspect.Parameter.POSITIONAL_OR_KEYWORD), *keep])


class Bench:
    """Runs the bodies of the selected tests of one file in threads; :meth:`result` waits for one of them."""

    def __init__(self, items: list, folder: Path, films: Path) -> None:
        self.pool = ThreadPoolExecutor(24)
        self.waiting = {}
        for n, item in enumerate(items):
            body = getattr(getattr(item, "function", None), "body", None)
            if body is None:
                continue
            tmp = folder / f"t{n}"
            tmp.mkdir()
            given = dict(item.callspec.params) if hasattr(item, "callspec") else {}
            names = body.__code__.co_varnames[: body.__code__.co_argcount]
            given |= {k: v for k, v in (("tmp", tmp), ("films", films)) if k in names}
            self.waiting[item.nodeid] = self.pool.submit(body, **given)

    def result(self, nodeid: str):
        return self.waiting[nodeid].result()

    def close(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture(scope="module")
def bench(request, tmp_path_factory):
    films = tmp_path_factory.getbasetemp() / "page-films"
    if not (films / "film.mpd").exists():
        make_films(films)
    global temp_root, YTDLP
    if not (exe := films.parent / YTDLP.name).exists():
        shutil.copy2(YTDLP, exe)  # it is started hundreds of times: not from a slow or remote drive
    YTDLP = exe
    items = [i for i in request.session.items if i.path == request.path]
    folder = tmp_path_factory.mktemp("runs")
    temp_root = folder / "temp"
    temp_root.mkdir()
    b = Bench(items, folder, films)
    yield b
    b.close()


@pytest.fixture
def outcome(bench, request):
    return lambda: bench.result(request.node.nodeid)
