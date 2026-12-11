#!/usr/bin/env python3
"""ytfast UI — a paste-a-link downloader that runs on your own computer.

Start it with `ytfast ui`. It serves a web page at http://127.0.0.1:8765 and
downloads with yt-dlp (videos, audio, thumbnails from 1000+ sites) and
gallery-dl (photos from Instagram, X, and other image sites) when installed.
Only listens on 127.0.0.1, so nothing outside your computer can use it.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

HOST = "127.0.0.1"
PORT = int(os.environ.get("YTFAST_PORT", "8765"))
OUTDIR = Path(os.environ.get("YTFAST_OUT", Path.home() / "Downloads" / "ytfast")).expanduser()
HERE = Path(__file__).resolve().parent
UI_FILE = HERE / "ui.html"
ALLOWED_ORIGINS = {"https://dheecodes.github.io", f"http://{HOST}:{PORT}", f"http://localhost:{PORT}"}

YTDLP = shutil.which("yt-dlp")
GALLERYDL = shutil.which("gallery-dl")
FFMPEG = shutil.which("ffmpeg")

SPEED = ["--concurrent-fragments", "16", "--http-chunk-size", "10M", "--throttled-rate", "100K",
         "--retries", "10", "--fragment-retries", "10", "--no-mtime", "--no-part"]
# Standalone ffmpeg builds may not find the system certificates; clip
# downloads make ffmpeg fetch from the site itself, so point it at them.
for _ca in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt"):
    if not os.environ.get("SSL_CERT_FILE") and os.path.isfile(_ca):
        os.environ["SSL_CERT_FILE"] = _ca
NAME = "%(title).120B [%(id)s].%(ext)s"
VIDEO_SORT = ["-S", "res,vcodec:h264,acodec:aac,ext:mp4:m4a", "--merge-output-format", "mp4", "--remux-video", "mp4"]
BROWSERS = {"", "chrome", "safari", "firefox", "edge", "brave", "arc"}
KINDS = {"video", "audio", "thumbnail", "photos"}

JOBS = {}
LOCK = threading.Lock()
PROG = re.compile(r"\[download\]\s+([\d.]+)%(?:.*?at\s+(\S+))?(?:.*?ETA\s+(\S+))?")


def valid_url(u):
    return isinstance(u, str) and re.match(r"^https?://[^\s]+$", u) is not None and len(u) < 4000


def cookie_args(browser, tool="yt-dlp"):
    return ["--cookies-from-browser", browser] if browser else []


def parse_time(t):
    """'90', '1:30', '1:02:03' or '1m30s' -> seconds (float); '' -> None."""
    t = str(t or "").strip().lower().replace(",", ".")
    if not t:
        return None
    m = re.fullmatch(r"(?:(\d+)h)?\s*(?:(\d+)m)?\s*(?:(\d+(?:\.\d+)?)s?)?", t)
    if m and any(m.groups()) and not re.fullmatch(r"\d+(\.\d+)?", t):
        h, mi, se = m.groups()
        return int(h or 0) * 3600 + int(mi or 0) * 60 + float(se or 0)
    parts = t.split(":")
    if len(parts) > 3 or not all(re.fullmatch(r"\d+(\.\d+)?", x) for x in parts):
        raise ValueError(t)
    secs = 0.0
    for x in parts:
        secs = secs * 60 + float(x)
    return secs


def fmt_time(s):
    s = int(round(s))
    return f"{s // 3600}h{s % 3600 // 60:02d}m{s % 60:02d}s" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def build_cmd(kind, url, quality, browser, playlist, workdir, clip=None):
    out = str(workdir / NAME)
    if clip and kind in ("video", "audio"):
        a, b = clip
        out = str(workdir / f"%(title).110B [%(id)s] clip {fmt_time(a)}-{fmt_time(b) if b else 'end'}.%(ext)s")
    if kind == "photos" and GALLERYDL:
        limit = [] if playlist else ["--range", "1-300"]
        return [GALLERYDL, "-D", str(workdir), *limit, *cookie_args(browser, "gallery-dl"), "--", url]
    cmd = [YTDLP, *SPEED, "--newline", "--progress", "-o", out, *cookie_args(browser)]
    if not playlist:
        cmd.append("--no-playlist")
    if kind == "video":
        q = int(quality) if str(quality).isdigit() else 0
        fmt = f"bv*[height<={q}]+ba/b[height<={q}]/bv*+ba/b" if q else "bv*+ba/b"
        cmd += ["-f", fmt, *VIDEO_SORT]
    elif kind == "audio":
        cmd += ["-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", "0", "--embed-thumbnail", "--add-metadata"]
    elif kind == "thumbnail":
        cmd += ["--skip-download", "--write-thumbnail", "--convert-thumbnails", "jpg"]
    elif kind == "photos":  # no gallery-dl: best effort with yt-dlp
        cmd += ["--write-thumbnail", "--convert-thumbnails", "jpg", "-f", "bv*+ba/b", *VIDEO_SORT]
    if clip and kind in ("video", "audio"):
        a, b = clip
        # Download only this part; cut exactly at the times (re-encodes just the clip).
        cmd += ["--download-sections", f"*{a:g}-{b:g}" if b else f"*{a:g}-inf", "--force-keyframes-at-cuts"]
    cmd += ["--", url]
    return cmd


def unique_dest(path):
    dest = OUTDIR / path.name
    n = 1
    while dest.exists():
        dest = OUTDIR / f"{path.stem} ({n}){path.suffix}"
        n += 1
    return dest


def stream(cmd, job, workdir, log):
    if job.get("cancel"):
        return 1
    # Own process group, so Cancel also stops the ffmpeg/aria2c it starts.
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                            start_new_session=True)
    job["pid"] = proc.pid
    for line in proc.stdout:
        line = line.rstrip()
        log.append(line)
        del log[:-40]
        m = PROG.search(line)
        if m:
            job.update(percent=float(m.group(1)), speed=m.group(2) or "", eta=m.group(3) or "")
        elif line.startswith(("[Merger]", "[ExtractAudio]", "[VideoConvertor]")):
            job["stage"] = "Finishing…"
        elif job["kind"] == "photos" and GALLERYDL and "/" in line:
            job["stage"] = f"Saved {sum(1 for p in workdir.rglob('*') if p.is_file())} file(s)…"
    return proc.wait()


def run_job(job_id):
    job = JOBS[job_id]
    workdir = OUTDIR / ".jobs" / job_id
    workdir.mkdir(parents=True, exist_ok=True)
    cmd = build_cmd(job["kind"], job["url"], job["quality"], job["browser"], job["playlist"], workdir, job.get("clip"))
    log = []
    try:
        code = stream(cmd, job, workdir, log)
        # Photos from a page gallery-dl doesn't know: scan the page for images.
        if job.get("cancel"):
            job.update(status="cancelled", stage="", speed="", eta="", error="Cancelled. Partial files were removed.")
            return
        if job["kind"] == "photos" and GALLERYDL and not any(workdir.rglob("*.*")) \
                and any("unsupported url" in l.lower() for l in log):
            job["stage"] = "Looking for images on the page…"
            code = stream(cmd[:-1] + ["generic:" + job["url"]], job, workdir, log)
        if job.get("cancel"):
            job.update(status="cancelled", stage="", speed="", eta="", error="Cancelled. Partial files were removed.")
            return
        files = []
        for f in sorted(p for p in workdir.rglob("*") if p.is_file()):
            if f.suffix in (".part", ".ytdl", ".temp") or ".f" in f.stem.split(" [")[-1]:
                continue
            dest = unique_dest(f)
            shutil.move(str(f), dest)
            files.append(dest.name)
        if files:
            job.update(status="done", percent=100, files=files, stage="")
        else:
            err = next((l for l in reversed(log) if "ERROR" in l or "error" in l.lower()), "") or (log[-1] if log else "")
            job.update(status="error", error=friendly_error(err, job), files=[])
        if code and files:
            job["warning"] = "Some items could not be downloaded."
    except Exception as e:  # noqa: BLE001
        job.update(status="error", error=str(e))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        job["finished"] = time.time()


def cancel_job(job):
    """Stop a running download and everything it started."""
    if job.get("status") != "running":
        return False
    job["cancel"] = True
    job["stage"] = "Cancelling…"
    pid = job.get("pid")
    if pid:
        def kill():
            for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 0)):
                try:
                    os.killpg(pid, sig)
                except (ProcessLookupError, PermissionError):
                    return
                for _ in range(wait * 10):
                    if job.get("status") != "running":
                        return
                    time.sleep(0.1)
        threading.Thread(target=kill, daemon=True).start()
    return True


def friendly_error(err, job):
    e = err.replace("ERROR: ", "")
    low = e.lower()
    if any(k in low for k in ("login", "sign in", "cookies", "private", "rate-limit", "not available", "registered users")):
        return e + "  →  Tip: pick your browser under “Use my login” (you must be signed in to the site there) and try again."
    if "unsupported url" in low:
        if job["kind"] != "photos":
            return e + "  →  Tip: for a page of pictures, choose “Photos”."
    if "no video" in low and job["kind"] in ("video", "audio"):
        return e + "  →  This post may be photos only: choose “Photos” or “Thumbnail”."
    return e or "Download failed."


def get_info(url, browser):
    cmd = [YTDLP, "-J", "--no-playlist", "--flat-playlist", "--no-warnings", *cookie_args(browser), "--", url]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if p.returncode != 0:
        err = next((l for l in p.stderr.splitlines() if "ERROR" in l), p.stderr.strip()[-300:])
        return {"ok": False, "error": friendly_error(err, {"kind": "video"})}
    d = json.loads(p.stdout)
    heights = sorted({f.get("height") for f in d.get("formats") or [] if f.get("height") and f.get("vcodec") != "none"}, reverse=True)
    thumb = d.get("thumbnail") or next((t.get("url") for t in reversed(d.get("thumbnails") or []) if t.get("url")), "")
    return {
        "ok": True,
        "title": d.get("title") or d.get("description", "")[:80] or "Untitled",
        "uploader": d.get("uploader") or d.get("channel") or "",
        "site": d.get("extractor_key") or "",
        "duration": d.get("duration"),
        "thumbnail": thumb,
        "heights": heights,
        "is_playlist": d.get("_type") == "playlist",
        "count": len(d.get("entries") or []) if d.get("_type") == "playlist" else 1,
        "has_video": d.get("_type") == "playlist" or bool(heights) or any(
            f.get("vcodec") != "none" for f in (d.get("formats") or [{"vcodec": d.get("vcodec")}] if d.get("url") or d.get("formats") else [])),
    }


def reveal(path):
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", str(path)])
    elif sys.platform.startswith("linux"):
        subprocess.run(["xdg-open", str(path.parent)])
    else:
        subprocess.run(["explorer", "/select,", str(path)])


def open_file(path):
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.run([opener, str(path)])


class Handler(BaseHTTPRequestHandler):
    server_version = "ytfast"

    def log_message(self, *a):
        pass

    def cors(self):
        origin = self.headers.get("Origin", "")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Vary", "Origin")

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 100_000:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    def host_ok(self):
        # Block DNS-rebinding: only answer requests addressed to this machine.
        return self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost")

    def origin_ok(self):
        o = self.headers.get("Origin")
        return o is None or o in ALLOWED_ORIGINS

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.end_headers()

    def do_GET(self):
        if not self.host_ok():
            return self.send_json({"error": "bad host"}, 403)
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            body = UI_FILE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return self.wfile.write(body)
        if path == "/api/ping":
            return self.send_json({"ok": True, "app": "ytfast", "outdir": str(OUTDIR),
                                   "gallery_dl": bool(GALLERYDL), "ffmpeg": bool(FFMPEG)})
        if path == "/api/jobs":
            with LOCK:
                jobs = sorted(JOBS.values(), key=lambda j: j["created"], reverse=True)[:30]
            return self.send_json([{k: v for k, v in j.items() if k != "pid"} for j in jobs])
        if path.startswith("/api/file/"):
            name = Path(path[len("/api/file/"):]).name
            from urllib.parse import unquote
            f = OUTDIR / unquote(name)
            if not f.is_file():
                return self.send_json({"error": "not found"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(f.stat().st_size))
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(f.name))
            self.end_headers()
            with open(f, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile)
            return
        self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        if not self.host_ok() or not self.origin_ok():
            return self.send_json({"error": "forbidden"}, 403)
        path = urlparse(self.path).path
        data = self.body()
        browser = data.get("browser", "") if data.get("browser", "") in BROWSERS else ""
        if path == "/api/info":
            if not valid_url(data.get("url")):
                return self.send_json({"ok": False, "error": "That isn't a link. Copy it from the address bar; it starts with https://"})
            try:
                return self.send_json(get_info(data["url"], browser))
            except subprocess.TimeoutExpired:
                return self.send_json({"ok": False, "error": "The site took too long to answer."})
        if path == "/api/download":
            url, kind = data.get("url"), data.get("kind", "video")
            if not valid_url(url) or kind not in KINDS:
                return self.send_json({"error": "That isn't a link. Copy it from the address bar; it starts with https://"}, 400)
            try:
                a, b = parse_time(data.get("start")), parse_time(data.get("end"))
            except ValueError:
                return self.send_json({"error": "Start/End time should look like 1:30 or 0:01:30 (minutes:seconds)."}, 400)
            clip = None
            if a is not None or b is not None:
                a = a or 0.0
                if b is not None and b <= a:
                    return self.send_json({"error": "End time must be after the start time."}, 400)
                clip = [a, b]
            job_id = uuid.uuid4().hex[:10]
            with LOCK:
                JOBS[job_id] = {"id": job_id, "url": url, "kind": kind, "quality": str(data.get("quality", "")),
                                "browser": browser, "playlist": bool(data.get("playlist")), "title": str(data.get("title", ""))[:200], "clip": clip,
                                "status": "running", "percent": 0, "speed": "", "eta": "", "stage": "Starting…",
                                "files": [], "error": "", "created": time.time()}
            threading.Thread(target=run_job, args=(job_id,), daemon=True).start()
            return self.send_json({"id": job_id})
        if path == "/api/cancel":
            job = JOBS.get(str(data.get("id", "")))
            if not job:
                return self.send_json({"error": "not found"}, 404)
            return self.send_json({"ok": cancel_job(job)})
        if path in ("/api/reveal", "/api/open"):
            f = OUTDIR / Path(str(data.get("file", ""))).name
            if not f.is_file():
                return self.send_json({"error": "not found"}, 404)
            (reveal if path == "/api/reveal" else open_file)(f)
            return self.send_json({"ok": True})
        self.send_json({"error": "not found"}, 404)


def main():
    if not YTDLP:
        sys.exit("yt-dlp is not installed. Run the ytfast installer again.")
    OUTDIR.mkdir(parents=True, exist_ok=True)
    url = f"http://{HOST}:{PORT}/"
    extra = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        print(f"ytfast UI is already running at {url}")
        webbrowser.open(url + extra)
        return
    # Leftover temp folders from downloads interrupted when the app last closed.
    shutil.rmtree(OUTDIR / ".jobs", ignore_errors=True)
    print(f"⚡ ytfast UI running at {url}  (saving to {OUTDIR})")
    if not GALLERYDL:
        print("   Tip: install gallery-dl for Instagram/X photo posts:  python3 -m pip install --user gallery-dl")
    print("   Keep this window open. Press Ctrl+C to stop.")
    if os.environ.get("YTFAST_NO_BROWSER") != "1":
        threading.Timer(0.6, lambda: webbrowser.open(url + extra)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        running = [j for j in JOBS.values() if j.get("status") == "running"]
        for j in running:
            cancel_job(j)
        deadline = time.time() + 5
        while any(j.get("status") == "running" for j in running) and time.time() < deadline:
            time.sleep(0.1)
        if running:
            print(f"\nStopped {len(running)} unfinished download(s).")
        print("\nStopped.")


if __name__ == "__main__":
    main()
