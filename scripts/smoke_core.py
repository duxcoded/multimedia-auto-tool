r"""End-to-end smoke test of mat.core (download / convert / cancel / hwaccel) without the UI.

Runs the real engines through DownloadQueue / ConvertQueue on a Qt event loop, exactly like
the app does, and verifies every output with ffprobe.

    .venv\Scripts\python.exe scripts\smoke_core.py [--url URL] [--out DIR] [--keep]

Output goes to %TEMP%\mat-smoke (local disk, never the repo). Settings/data dirs are redirected
to that folder too, so the user's real settings.json is never touched. Exit code 0 = all PASS.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

DEFAULT_URL = "https://www.youtube.com/watch?v=dM9oozHmNPc"
ENGINE_EXES = {"yt-dlp.exe", "ffmpeg.exe", "ffprobe.exe", "deno.exe"}


def main() -> int:  # noqa: C901 - linear script
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "mat-smoke"))
    ap.add_argument("--keep", action="store_true", help="do not wipe the output folder first")
    ns = ap.parse_args()

    out = Path(ns.out)
    if out.exists() and not ns.keep:
        shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    # isolate settings / data from the real profile (engines then resolve to build/engines)
    os.environ["MAT_DATA_DIR"] = str(out / "_data")
    os.environ["MAT_CONFIG_DIR"] = str(out / "_config")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtCore import QCoreApplication

    from mat.core import converter as cv
    from mat.core import downloader as dl
    from mat.core import engines, hwaccel

    app = QCoreApplication.instance() or QCoreApplication(sys.argv)
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str) -> None:
        results.append((name, ok, detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}", flush=True)

    def spin(cond, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while not cond():
            if time.monotonic() > end:
                return False
            app.processEvents()
            time.sleep(0.02)
        return True

    ffprobe = engines.require("ffprobe")

    def streams(path: str | Path) -> list[dict]:
        r = subprocess.run(
            [str(ffprobe), "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,width,height,sample_rate,sample_fmt,bits_per_raw_sample,bit_rate"
             ":format=bit_rate,duration", "-of", "json", str(path)],
            capture_output=True, **engines.popen_kwargs(),
        )
        data = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
        fmt = data.get("format", {})
        ss = data.get("streams", [])
        for s in ss:
            s["_format_bit_rate"] = fmt.get("bit_rate")
            s["_duration"] = fmt.get("duration")
        return ss

    def first(ss: list[dict], kind: str) -> dict:
        return next((s for s in ss if s.get("codec_type") == kind), {})

    def descendants() -> list[tuple[int, str]]:
        """(pid, name) of every live process descending from this Python process."""
        ps = (
            "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name | "
            "ConvertTo-Json -Compress"
        )
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                           **engines.popen_kwargs())
        rows = json.loads(r.stdout.decode("utf-8", "replace") or "[]")
        kids: dict[int, list[tuple[int, str]]] = {}
        for row in rows:
            kids.setdefault(int(row["ParentProcessId"] or 0), []).append((int(row["ProcessId"]), row["Name"]))
        found, stack = [], [os.getpid()]
        while stack:
            for pid, name in kids.get(stack.pop(), []):
                if name.lower() in ("powershell.exe", "conhost.exe"):
                    continue
                found.append((pid, name))
                stack.append(pid)
        return found

    def alive(pids: list[int]) -> list[int]:
        if not pids:
            return []
        r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, **engines.popen_kwargs())
        live = set()
        for line in r.stdout.decode("utf-8", "replace").splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) > 1 and parts[1].isdigit():
                live.add(int(parts[1]))
        return [p for p in pids if p in live]

    print("== engines")
    for name, info in engines.status().items():
        print(f"   {name:8s} {info.version or '-':40s} {info.path}")

    # ---- 0. hwaccel -----------------------------------------------------------------------------
    t0 = time.monotonic()
    caps = hwaccel.detect()
    check("hwaccel.detect", True,
          f"working={caps.encoders() or 'none'} ffmpeg={caps.ffmpeg_version} ({time.monotonic() - t0:.1f}s)")
    print(f"   h264 -> {caps.encoder_for('h264')}, hevc -> {caps.encoder_for('hevc')}, av1 -> {caps.encoder_for('av1')}")

    # ---- 1. probe -----------------------------------------------------------------------------
    t0 = time.monotonic()
    mi = dl.probe(ns.url)
    check("probe", bool(mi.title) and bool(mi.available_heights),
          f"'{mi.title[:50]}' {mi.duration}s heights={mi.available_heights} ({time.monotonic() - t0:.1f}s)")

    # ---- 2/3. downloads ------------------------------------------------------------------------
    dq = dl.DownloadQueue(max_parallel=2)
    states: dict[str, str] = {}
    outputs: dict[str, str] = {}
    errs: dict[str, tuple[str, str]] = {}
    statuses: dict[str, list[str]] = {}

    def track(job_id: str, job) -> None:
        statuses[job_id] = []
        job.status_changed.connect(lambda k, j=job_id: statuses[j].append(k))
        job.finished.connect(lambda p, j=job_id: outputs.__setitem__(j, p))
        job.failed.connect(lambda k, r, j=job_id: errs.__setitem__(j, (k, r[-1500:])))

    dq.job_added.connect(track)
    dq.job_finished.connect(lambda j, s: states.__setitem__(j, s))

    want = "1080" if 1080 in mi.available_heights else str(max(h for h in mi.available_heights if h <= 1080))
    dl_dir = out / "downloads"
    a_id = dq.add(dl.DownloadOptions(url=ns.url, mode="audio", audio_format="mp3", output_dir=dl_dir,
                                     embed_thumbnail=True))
    v_id = dq.add(dl.DownloadOptions(url=ns.url, mode="video", quality=want, container="mp4", output_dir=dl_dir))
    t0 = time.monotonic()
    spin(lambda: a_id in states and v_id in states, 900)
    print(f"   downloads finished in {time.monotonic() - t0:.1f}s; status keys: {statuses}")

    mp3 = outputs.get(a_id)
    if mp3:
        a = first(streams(mp3), "audio")
        br = int(a.get("bit_rate") or a.get("_format_bit_rate") or 0)
        check("download audio mp3 320k", a.get("codec_name") == "mp3" and 300_000 <= br <= 330_000,
              f"{Path(mp3).name} codec={a.get('codec_name')} bit_rate={br} sr={a.get('sample_rate')}")
    else:
        check("download audio mp3 320k", False, f"state={states.get(a_id)} err={errs.get(a_id)}")

    mp4 = outputs.get(v_id)
    if mp4:
        s = streams(mp4)
        v, a = first(s, "video"), first(s, "audio")
        ok = Path(mp4).suffix == ".mp4" and v.get("codec_name") in ("h264", "vp9", "av1") and str(v.get("height")) == want
        check(f"download video {want}p mp4", ok,
              f"{Path(mp4).name} video={v.get('codec_name')} {v.get('width')}x{v.get('height')} audio={a.get('codec_name')}")
    else:
        check(f"download video {want}p mp4", False, f"state={states.get(v_id)} err={errs.get(v_id)}")

    # ---- 4/5. conversions ------------------------------------------------------------------------
    cq = cv.ConvertQueue(max_parallel=2, caps=caps)
    c_states: dict[str, str] = {}
    c_out: dict[str, str] = {}
    c_err: dict[str, tuple[str, str]] = {}
    c_jobs: dict[str, object] = {}

    def ctrack(job_id: str, job) -> None:
        c_jobs[job_id] = job
        job.finished.connect(lambda p, j=job_id: c_out.__setitem__(j, p))
        job.failed.connect(lambda k, r, j=job_id: c_err.__setitem__(j, (k, r[-1500:])))

    cq.job_added.connect(ctrack)
    cq.job_finished.connect(lambda j, s: c_states.__setitem__(j, s))
    conv_dir = out / "converted"
    jobs: dict[str, str] = {}
    if mp4:
        jobs["hevc4k"] = cq.add(cv.ConvertOptions(Path(mp4), conv_dir, "video", "mp4_h265", resolution="2160",
                                                  trim_end=5.0, hw_accel=True))
    if mp3:
        jobs["flac"] = cq.add(cv.ConvertOptions(Path(mp3), conv_dir, "audio", "flac", sample_rate="96000",
                                                bit_depth="24"))
        jobs["wav"] = cq.add(cv.ConvertOptions(Path(mp3), conv_dir, "audio", "wav", bit_depth="24"))
    t0 = time.monotonic()
    spin(lambda: all(j in c_states for j in jobs.values()), 900)
    print(f"   conversions finished in {time.monotonic() - t0:.1f}s")

    def conv_result(tag: str):
        j = jobs.get(tag)
        return (c_out.get(j), c_err.get(j), c_jobs.get(j)) if j else (None, ("not run", ""), None)

    path, err, job = conv_result("hevc4k")
    if path:
        s = streams(path)
        v = first(s, "video")
        ok = v.get("codec_name") == "hevc" and v.get("width") == 3840 and v.get("height") == 2160
        check("convert H.265 2160p (5 s)", ok,
              f"{Path(path).name} {v.get('codec_name')} {v.get('width')}x{v.get('height')} "
              f"encoder={getattr(job, 'used_encoder', '?')} duration={s[0].get('_duration') if s else '?'}")
    else:
        check("convert H.265 2160p (5 s)", False, str(err))

    path, err, job = conv_result("flac")
    if path:
        a = first(streams(path), "audio")
        ok = (a.get("codec_name") == "flac" and a.get("sample_fmt") == "s32"
              and str(a.get("bits_per_raw_sample")) == "24" and str(a.get("sample_rate")) == "96000")
        check("convert FLAC 24-bit 96 kHz", ok,
              f"{Path(path).name} {a.get('codec_name')} {a.get('sample_fmt')} bits={a.get('bits_per_raw_sample')} "
              f"sr={a.get('sample_rate')}")
    else:
        check("convert FLAC 24-bit 96 kHz", False, str(err))

    path, err, job = conv_result("wav")
    if path:
        a = first(streams(path), "audio")
        check("convert WAV 24-bit", a.get("codec_name") == "pcm_s24le",
              f"{Path(path).name} {a.get('codec_name')} sr={a.get('sample_rate')}")
    else:
        check("convert WAV 24-bit", False, str(err))

    # ---- 6. cancel a download mid-way --------------------------------------------------------------
    cancel_dir = out / "cancel"
    progress: dict[str, float] = {}
    seen_pids: list[tuple[int, str]] = []

    def ctrack_dl(job_id: str, job) -> None:
        job.progress.connect(lambda p, s, e, j=job_id: progress.__setitem__(j, p))

    dq.job_added.connect(ctrack_dl)
    x_id = dq.add(dl.DownloadOptions(url=ns.url, mode="video", quality="best", container="mkv",
                                     output_dir=cancel_dir, rate_limit="300K"))
    started = spin(lambda: progress.get(x_id, 0) > 1.0 or x_id in states, 180)
    seen_pids = descendants()
    parts_before = sorted(p.name for p in cancel_dir.glob("*")) if cancel_dir.exists() else []
    print(f"   cancel: progress={progress.get(x_id, 0):.1f}% children={seen_pids} files={parts_before}")
    dq.cancel(x_id)
    spin(lambda: x_id in states, 60)
    time.sleep(0.5)
    left = alive([p for p, _ in seen_pids])
    junk = sorted(p.name for p in cancel_dir.glob("*")) if cancel_dir.exists() else []
    check(
        "cancel download mid-way",
        started and states.get(x_id) == "cancelled" and bool(seen_pids) and not left and not junk,
        f"state={states.get(x_id)} killed={[n for _, n in seen_pids]} still_alive={left} files_left={junk}",
    )

    # ---- 7. cancel a conversion mid-way --------------------------------------------------------------
    if mp4:
        cprog: dict[str, float] = {}
        cq.job_added.connect(lambda j, job: job.progress.connect(lambda p, s, e, jj=j: cprog.__setitem__(jj, p)))
        y_id = cq.add(cv.ConvertOptions(Path(mp4), out / "cancel_conv", "video", "mp4_h265", resolution="2160",
                                        hw_accel=False))
        spin(lambda: cprog.get(y_id, 0) > 0.5 or y_id in c_states, 120)
        kids = descendants()
        cq.cancel(y_id)
        spin(lambda: y_id in c_states, 60)
        time.sleep(0.5)
        left = alive([p for p, _ in kids])
        junk = sorted(p.name for p in (out / "cancel_conv").glob("*")) if (out / "cancel_conv").exists() else []
        check("cancel convert mid-way", c_states.get(y_id) == "cancelled" and not left and not junk,
              f"state={c_states.get(y_id)} killed={[n for _, n in kids]} still_alive={left} files_left={junk}")

    # ---- 8. nothing left behind ---------------------------------------------------------------------
    dq.shutdown(5000)
    cq.shutdown(5000)
    spin(lambda: not dq._threads and not cq._threads, 10)
    rest = [d for d in descendants() if d[1].lower() in ENGINE_EXES or d[1].lower() == "python.exe"]
    check("no child processes left", not rest, f"descendants={rest}")

    print("\n== summary")
    for name, ok, _ in results:
        print(f"   {'PASS' if ok else 'FAIL'}  {name}")
    print(f"   output: {out}")
    failed = [r for r in results if not r[1]]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
