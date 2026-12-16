#!/usr/bin/env python3
"""ytfast UI — a paste-a-link downloader that runs on your own computer.

Start it with `ytfast ui`. It serves a web page at http://127.0.0.1:8765 and
downloads with yt-dlp (videos, audio, thumbnails from 1000+ sites) and
gallery-dl (photos from Instagram, X, and other image sites) when installed.
Only listens on 127.0.0.1, so nothing outside your computer can use it.

Online server mode (YTFAST_PUBLIC=1, used by the Dockerfile): listens on all
interfaces at $PORT, keeps each visitor's downloads private to that visitor,
sends finished files to the visitor's browser and deletes them after an hour.
"""
import html
import json
import os
import re
import shutil
import signal
import socket
import ipaddress
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

PUBLIC = os.environ.get("YTFAST_PUBLIC") == "1"
HOST = "0.0.0.0" if PUBLIC else "127.0.0.1"
PORT = int(os.environ.get("PORT") or os.environ.get("YTFAST_PORT", "8765"))
OUTDIR = Path(os.environ.get("YTFAST_OUT") or ("/tmp/ytfast" if PUBLIC else Path.home() / "Downloads" / "ytfast")).expanduser()
# Online server limits
KEEP_SECS = int(os.environ.get("YTFAST_KEEP_MINUTES", "60")) * 60   # files deleted after this
MAX_RUNNING = int(os.environ.get("YTFAST_MAX_JOBS", "3"))            # downloads at once, all visitors
MAX_PER_CLIENT = 2                                                   # downloads at once, per visitor
MAX_FILESIZE = os.environ.get("YTFAST_MAX_FILESIZE", "1500M")
JOB_TIMEOUT = int(os.environ.get("YTFAST_JOB_TIMEOUT", "1200"))      # seconds
PROXY = os.environ.get("YTFAST_PROXY", "")                         # optional proxy for the online server
COOKIES = ""   # optional cookies.txt for the server (YTFAST_COOKIES_FILE), copied to a writable place
HERE = Path(__file__).resolve().parent
UI_FILE = HERE / "ui.html"
ALLOWED_ORIGINS = {"https://dheecodes.github.io", f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}",
                   *filter(None, os.environ.get("YTFAST_ORIGINS", "").split(","))}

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


# YouTube often refuses cloud servers through its normal web player. On the
# online server, try YouTube's other players in turn and remember which works.
YT_RE = re.compile(r"(^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com)$")
YT_CLIENTS = ["", "tv_simply", "web_safari", "mweb", "tv", "web_embedded", "android_vr", "ios", "web_creator"]
YT_BLOCKED = ("player response", "not a bot", "sign in to confirm", "po token", "http error 403",
              "video unavailable", "requested format is not available", "only images are available",
              "page needs to be reloaded", "precondition check failed", "no player url",
              "failed to extract", "unable to extract", "nsig", "n challenge", "content isn't available")
yt_good = [""]   # the player that worked last


def is_youtube(u):
    return bool(YT_RE.search((urlparse(u).hostname or "").lower()))


def yt_order():
    return [yt_good[0]] + [c for c in YT_CLIENTS if c != yt_good[0]]


def yt_args(client):
    return ["--extractor-args", f"youtube:player_client={client}"] if client else []


def yt_blocked(text):
    t = text.lower()
    return any(k in t for k in YT_BLOCKED)


def cookie_args(browser, tool="yt-dlp"):
    if PUBLIC:
        extra = ["--proxy", PROXY] if PROXY and tool == "yt-dlp" else []
        return extra + (["--cookies", COOKIES] if COOKIES else [])
    return ["--cookies-from-browser", browser] if browser else []


def public_url_ok(u):
    """Online server: only fetch public internet addresses (no localhost / private network)."""
    host = urlparse(u).hostname or ""
    if not host or host.endswith((".local", ".internal", "localhost")):
        return False
    try:
        addrs = {a[4][0] for a in socket.getaddrinfo(host, None)}
    except OSError:
        return False
    return bool(addrs) and all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs)


# Pinterest's app shares pin.it short links, which yt-dlp can't open: expand them first.
PIN_RE = re.compile(r"(^|\.)(pinterest\.[a-z.]+|pin\.it|pinimg\.com)$")


def expand_url(u):
    if (urlparse(u).hostname or "").lower() != "pin.it":
        return u
    import urllib.request
    try:
        req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=15) as r:
            final = r.geturl()
    except Exception:
        return u
    if not PIN_RE.search((urlparse(final).hostname or "").lower()):
        return u
    m = re.search(r"/pin/(?:[\w-]+--)?(\d+)", final)
    return f"https://www.pinterest.com/pin/{m.group(1)}/" if m else final


# Pinterest shuts automated tools out of the data yt-dlp reads, so pins are looked
# up through Pinterest's public embed service (what other sites use to show pins).
PIN_ID_RE = re.compile(r"/pin/(?:[\w-]+--)?(\d+)")
PIN_CACHE = {}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def _pinimg(u):
    return isinstance(u, str) and u.startswith("https://") and \
        re.search(r"(^|\.)pinimg\.com$", (urlparse(u).hostname or "").lower()) is not None


def _video_lists(o):
    if isinstance(o, dict):
        if isinstance(o.get("video_list"), dict):
            yield o["video_list"]
        for v in o.values():
            yield from _video_lists(v)
    elif isinstance(o, list):
        for v in o:
            yield from _video_lists(v)


def pin_data(url):
    if not PIN_RE.search((urlparse(url).hostname or "").lower()):
        return None
    m = PIN_ID_RE.search(urlparse(url).path)
    if not m:
        return None
    pid = m.group(1)
    hit = PIN_CACHE.get(pid)
    if hit and time.time() - hit[0] < 900:
        return hit[1]
    import urllib.request
    try:
        req = urllib.request.Request(f"https://widgets.pinterest.com/v3/pidgets/pins/info/?pin_ids={pid}",
                                     headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            p = (json.load(r).get("data") or [None])[0]
    except Exception:
        return None
    if not isinstance(p, dict):
        return None
    hls = mp4 = None
    height, dur, vthumb = 0, None, ""
    for vl in _video_lists({"videos": p.get("videos"), "story": p.get("story_pin_data")}):
        for k, v in vl.items():
            if not isinstance(v, dict) or not _pinimg(v.get("url")):
                continue
            dur = dur or (v.get("duration") or 0) / 1000 or None
            vthumb = vthumb or v.get("thumbnail") or ""
            if v["url"].endswith(".m3u8"):
                hls = hls or v["url"]
            elif v["url"].endswith(".mp4") and (v.get("height") or 0) >= height:
                mp4 = v["url"]
            height = max(height, v.get("height") or 0)
        if hls or mp4:
            break
    imgs = p.get("images") or {}
    small = next((imgs[k]["url"] for k in ("564x", "474x", "236x") if isinstance(imgs.get(k), dict)), "")
    if not _pinimg(small):
        small = vthumb if _pinimg(vthumb) else ""
    big = re.sub(r"/(\d+x|\d+x\d+)/", "/originals/", small, count=1) if small else ""
    desc = html.unescape(p.get("description") or "").strip().splitlines()
    title = (desc[0] if desc and desc[0].strip() else "") or "Pinterest pin"
    info = {"id": pid, "title": title[:100], "uploader": ((p.get("pinner") or {}).get("full_name") or ""),
            "video": hls or mp4, "height": height, "duration": dur,
            "images": [u for u in (big, small) if u], "thumbnail": small or vthumb}
    if not info["video"] and not info["images"]:
        return None
    PIN_CACHE[pid] = (time.time(), info)
    return info


# Saves a picture: tries each link in turn (full size first).
FETCH_IMG = r"""
import sys, urllib.request
base = sys.argv[1]
for u in sys.argv[2:]:
    ext = u.rsplit(".", 1)[-1].split("?")[0].lower()
    ext = ext if ext in ("jpg", "jpeg", "png", "gif", "webp") else "jpg"
    try:
        req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        if data:
            open(base + "." + ext, "wb").write(data)
            print("[download] 100% of the picture", flush=True)
            sys.exit(0)
    except Exception as e:
        print("could not get", u, e, flush=True)
print("ERROR: Could not download the picture.", flush=True)
sys.exit(1)
"""


def safe_name(t):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", t).strip()[:110] or "Pinterest pin"


def speed_args(url):
    # Pinterest serves videos as byte ranges; splitting them into chunks breaks the download.
    if PIN_RE.search((urlparse(url).hostname or "").lower()):
        i = SPEED.index("--http-chunk-size")
        return SPEED[:i] + SPEED[i + 2:]
    return SPEED


def photo_info(url):
    """yt-dlp found no video: see whether gallery-dl can get the post's pictures."""
    try:
        g = subprocess.run([GALLERYDL, "-g", "--range", "1", "--", url], capture_output=True, text=True, timeout=45)
    except subprocess.TimeoutExpired:
        return None
    first = next((l.strip() for l in g.stdout.splitlines() if l.strip().startswith("http")), "")
    if not first:
        return None
    return {"ok": True, "title": "Photo post", "uploader": "", "site": (urlparse(url).hostname or "").removeprefix("www."),
            "duration": None, "thumbnail": first, "heights": [], "is_playlist": False, "count": 1, "has_video": False}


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


def build_cmd(kind, url, quality, browser, playlist, workdir, clip=None, yt_client="", name=None):
    stem = name.replace("%", "%%") if name else "%(title).110B [%(id)s]"
    out = str(workdir / (stem + ".%(ext)s")) if name else str(workdir / NAME)
    if clip and kind in ("video", "audio"):
        a, b = clip
        out = str(workdir / f"{stem} clip {fmt_time(a)}-{fmt_time(b) if b else 'end'}.%(ext)s")
    if kind == "photos" and GALLERYDL:
        limit = ["--range", "1-60"] if PUBLIC else ([] if playlist else ["--range", "1-300"])
        return [GALLERYDL, "-D", str(workdir), *limit, *cookie_args(browser, "gallery-dl"), "--", url]
    cmd = [YTDLP, *speed_args(url), "--newline", "--progress", "-o", out, *cookie_args(browser), *yt_args(yt_client)]
    if not playlist:
        cmd.append("--no-playlist")
    if PUBLIC:
        cmd += ["--max-filesize", MAX_FILESIZE, "--playlist-items", "1:25"]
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


def unique_dest(path, folder=None):
    folder = folder or OUTDIR
    dest = folder / path.name
    n = 1
    while dest.exists():
        dest = folder / f"{path.stem} ({n}){path.suffix}"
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
    retry_yt = PUBLIC and is_youtube(job["url"]) and job["kind"] != "photos"
    clients = yt_order() if retry_yt else [""]
    cmd = build_cmd(job["kind"], job["url"], job["quality"], job["browser"], job["playlist"], workdir, job.get("clip"), clients[0])
    pin = pin_data(job["url"])
    if pin:
        name = f"{safe_name(pin['title'])} [{pin['id']}]"
        if job["kind"] in ("video", "audio") and pin["video"]:
            cmd = build_cmd(job["kind"], pin["video"], job["quality"], "", False, workdir, job.get("clip"), name=name)
        else:  # photos, thumbnail, or a photo pin
            cmd = [sys.executable, "-c", FETCH_IMG, str(workdir / name), *pin["images"]]
    log = []
    dest_dir = OUTDIR / "files" / job_id if PUBLIC else OUTDIR
    timer = None
    if PUBLIC:
        def too_long():
            job["timed_out"] = True
            cancel_job(job)
        timer = threading.Timer(JOB_TIMEOUT, too_long)
        timer.daemon = True
        timer.start()
    try:
        code = stream(cmd, job, workdir, log)
        # Online server + YouTube refused us: try YouTube's other players.
        for c in clients[1:]:
            if job.get("cancel") or code == 0 or not yt_blocked("\n".join(log[-8:])):
                break
            shutil.rmtree(workdir, ignore_errors=True)
            workdir.mkdir(parents=True, exist_ok=True)
            job.update(stage="YouTube is slow to answer, trying another way…", percent=0)
            log.clear()
            cmd = build_cmd(job["kind"], job["url"], job["quality"], job["browser"], job["playlist"], workdir, job.get("clip"), c)
            code = stream(cmd, job, workdir, log)
            if not code:
                yt_good[0] = c
        # Photos from a page gallery-dl doesn't know: scan the page for images.
        if job.get("cancel"):
            job.update(status="cancelled", stage="", speed="", eta="", error=CANCEL_MSG(job))
            return
        if job["kind"] == "photos" and GALLERYDL and not any(workdir.rglob("*.*")) \
                and any("unsupported url" in l.lower() for l in log):
            job["stage"] = "Looking for images on the page…"
            code = stream(cmd[:-1] + ["generic:" + job["url"]], job, workdir, log)
        if job.get("cancel"):
            job.update(status="cancelled", stage="", speed="", eta="", error=CANCEL_MSG(job))
            return
        files = []
        for f in sorted(p for p in workdir.rglob("*") if p.is_file()):
            if f.suffix in (".part", ".ytdl", ".temp") or ".f" in f.stem.split(" [")[-1]:
                continue
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = unique_dest(f, dest_dir)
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
        if timer:
            timer.cancel()
        shutil.rmtree(workdir, ignore_errors=True)
        job["finished"] = time.time()


def CANCEL_MSG(job):
    if job.get("timed_out"):
        return f"Stopped: it took longer than {JOB_TIMEOUT // 60} minutes. Try a lower quality or a shorter clip."
    return "Cancelled. Partial files were removed."


def cleanup_loop():
    """Online server: forget finished jobs and delete their files after KEEP_SECS."""
    while True:
        time.sleep(60)
        now = time.time()
        with LOCK:
            old = [i for i, j in JOBS.items() if j.get("finished") and now - j["finished"] > KEEP_SECS]
            for i in old:
                JOBS.pop(i, None)
        for i in old:
            shutil.rmtree(OUTDIR / "files" / i, ignore_errors=True)
        # Anything orphaned (e.g. after a restart)
        for d in (OUTDIR / "files").glob("*"):
            if d.name not in JOBS and now - d.stat().st_mtime > KEEP_SECS:
                shutil.rmtree(d, ignore_errors=True)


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
    if "[pinterest]" in low and ("403" in low or "not permitted" in low):
        return "Pinterest is limiting " + ("the server" if PUBLIC else "your connection") + " for a few minutes. Please try again shortly."
    if PUBLIC and "[youtube]" in low and yt_blocked(low) and "private video" not in low:
        return ("YouTube is blocking the online server right now, so this video can't be downloaded here. "
                "Other sites (X, Facebook, TikTok, Instagram public posts…) still work.")
    if any(k in low for k in ("login", "sign in", "cookies", "private", "rate-limit", "not available", "registered users")):
        if PUBLIC:
            if "not a bot" in low or "sign in to confirm" in low:
                return "The site is blocking the online server right now. Try again later, or use the free ytfast app on your computer (see the website)."
            return e + "  →  This post needs a login, which the online version can't use. The free ytfast app on your computer can use your own login."
        return e + "  →  Tip: pick your browser under “Use my login” (you must be signed in to the site there) and try again."
    if "unsupported url" in low:
        if job["kind"] != "photos":
            return e + "  →  Tip: for a page of pictures, choose “Photos”."
    if "no video" in low and job["kind"] in ("video", "audio"):
        return e + "  →  This post may be photos only: choose “Photos” or “Thumbnail”."
    return e or "Download failed."


def get_info(url, browser):
    pin = pin_data(url)
    if pin:
        return {"ok": True, "title": pin["title"], "uploader": pin["uploader"], "site": "Pinterest",
                "duration": pin["duration"], "thumbnail": pin["thumbnail"], "heights": [pin["height"]] if pin["height"] else [],
                "is_playlist": False, "count": 1, "has_video": bool(pin["video"])}
    clients = yt_order() if PUBLIC and is_youtube(url) else [""]
    t0 = time.time()
    for c in clients:
        if time.time() - t0 > 75:
            break
        cmd = [YTDLP, "-J", "--no-playlist", "--flat-playlist", "--no-warnings", *cookie_args(browser), *yt_args(c), "--", url]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        if p.returncode == 0:
            if len(clients) > 1:
                yt_good[0] = c
            break
        if not yt_blocked(p.stderr):
            break
    if p.returncode != 0:
        if GALLERYDL and "no video formats" in p.stderr.lower():
            info = photo_info(url)
            if info:
                return info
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
        if PUBLIC:
            return True
        # Block DNS-rebinding: only answer requests addressed to this machine.
        return self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost")

    def origin_ok(self):
        o = self.headers.get("Origin")
        if PUBLIC and o and urlparse(o).netloc == self.headers.get("Host", ""):
            return True  # the server's own page
        return o is None or o in ALLOWED_ORIGINS

    def client(self):
        """Online server: each visitor's browser sends a random id; jobs are visible only to it."""
        if not PUBLIC:
            return ""
        c = self.headers.get("X-Ytfast-Client", "")
        return c if re.fullmatch(r"[A-Za-z0-9-]{16,64}", c) else None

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
            return self.send_json({"ok": True, "app": "ytfast", "outdir": "" if PUBLIC else str(OUTDIR),
                                   "public": PUBLIC, "keep_minutes": KEEP_SECS // 60,
                                   "gallery_dl": bool(GALLERYDL), "ffmpeg": bool(FFMPEG)})
        if path == "/api/jobs":
            me = self.client()
            with LOCK:
                jobs = sorted((j for j in JOBS.values() if j.get("client", "") == me), key=lambda j: j["created"], reverse=True)[:30]
            return self.send_json([{k: v for k, v in j.items() if k not in ("pid", "client")} for j in jobs])
        if path.startswith("/api/file/"):
            from urllib.parse import unquote
            rest = unquote(path[len("/api/file/"):])
            if PUBLIC:
                # /api/file/<job id>/<name>; the long random job id is the key to the file.
                job_id, _, name = rest.partition("/")
                if not re.fullmatch(r"[0-9a-f]{32}", job_id):
                    return self.send_json({"error": "not found"}, 404)
                f = OUTDIR / "files" / job_id / Path(name).name
            else:
                f = OUTDIR / Path(rest).name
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
        browser = data.get("browser", "") if data.get("browser", "") in BROWSERS and not PUBLIC else ""
        me = self.client()
        if me is None:
            return self.send_json({"error": "Please reload the page."}, 400)
        if path == "/api/info":
            if valid_url(data.get("url")):
                data["url"] = expand_url(data["url"])
            if not valid_url(data.get("url")):
                return self.send_json({"ok": False, "error": "That isn't a link. Copy it from the address bar; it starts with https://"})
            if PUBLIC and not public_url_ok(data["url"]):
                return self.send_json({"ok": False, "error": "That address can't be reached from the server."})
            try:
                return self.send_json(get_info(data["url"], browser))
            except subprocess.TimeoutExpired:
                return self.send_json({"ok": False, "error": "The site took too long to answer."})
        if path == "/api/download":
            url, kind = data.get("url"), data.get("kind", "video")
            if valid_url(url):
                url = expand_url(url)
            if not valid_url(url) or kind not in KINDS:
                return self.send_json({"error": "That isn't a link. Copy it from the address bar; it starts with https://"}, 400)
            if PUBLIC:
                if not public_url_ok(url):
                    return self.send_json({"error": "That address can't be reached from the server."}, 400)
                with LOCK:
                    running = [j for j in JOBS.values() if j["status"] == "running"]
                if sum(j.get("client") == me for j in running) >= MAX_PER_CLIENT:
                    return self.send_json({"error": f"You already have {MAX_PER_CLIENT} downloads running. Wait for one to finish or cancel it."}, 429)
                if len(running) >= MAX_RUNNING:
                    return self.send_json({"error": "The server is busy with other downloads. Try again in a minute."}, 429)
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
            job_id = uuid.uuid4().hex if PUBLIC else uuid.uuid4().hex[:10]
            with LOCK:
                JOBS[job_id] = {"id": job_id, "client": me, "url": url, "kind": kind, "quality": str(data.get("quality", "")),
                                "browser": browser, "playlist": bool(data.get("playlist")), "title": str(data.get("title", ""))[:200], "clip": clip,
                                "status": "running", "percent": 0, "speed": "", "eta": "", "stage": "Starting…",
                                "files": [], "error": "", "created": time.time()}
            threading.Thread(target=run_job, args=(job_id,), daemon=True).start()
            return self.send_json({"id": job_id})
        if path == "/api/cancel":
            job = JOBS.get(str(data.get("id", "")))
            if not job or job.get("client", "") != me:
                return self.send_json({"error": "not found"}, 404)
            return self.send_json({"ok": cancel_job(job)})
        if path in ("/api/reveal", "/api/open") and not PUBLIC:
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
    if PUBLIC:
        global COOKIES
        src = os.environ.get("YTFAST_COOKIES_FILE", "")
        if src and os.path.isfile(src):
            COOKIES = str(OUTDIR / "cookies.txt")
            shutil.copy(src, COOKIES)
        shutil.rmtree(OUTDIR / "files", ignore_errors=True)
        threading.Thread(target=cleanup_loop, daemon=True).start()
        print(f"⚡ ytfast online server on port {PORT}  (files kept {KEEP_SECS // 60} min, cookies: {'yes' if COOKIES else 'no'})", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return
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
