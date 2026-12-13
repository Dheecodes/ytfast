# ytfast ⚡

**Website:** https://dheecodes.github.io/ytfast/

Paste a link, download anything: videos (MP4), songs (MP3), thumbnails and photos from **YouTube, Instagram, X, Facebook, TikTok and 1000+ sites**. Built on [yt-dlp](https://github.com/yt-dlp/yt-dlp) and [gallery-dl](https://github.com/mikf/gallery-dl), and it runs on your own computer.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/Dheecodes/ytfast/main/install.sh | bash
```

This installs `ytfast`, the `ytfast ui` app, `yt-dlp` and `gallery-dl` if you don't have them. It also needs **ffmpeg**, which the installer adds with Homebrew or apt when it can.

## The paste-a-link app

```bash
ytfast ui
```

Opens a page in your browser with three sections:

- **YouTube**: Video MP4 · Song/Music MP3 · Thumbnail
- **Instagram**: Reels/posts MP4 · Audio MP3 · Photos · Thumbnail
- **X · Facebook · any site**: Video MP4 · Audio MP3 · Photos/Images · Thumbnail

Paste a link (the section is picked for you), choose what you want, and click **Download**. You get a preview, a progress bar and Open / Show in folder buttons. For private or login-only posts (common on Instagram), choose your browser under **Use my login from**; you must be signed in to the site in that browser.

The [website](https://dheecodes.github.io/ytfast/) has the same paste box: it hands your link to the app running on your computer.

## Command line

```bash
ytfast                                                       # asks you to paste a link
ytfast "https://www.youtube.com/watch?v=VIDEO_ID"            # best quality, MP4
ytfast -q 1080 "https://www.youtube.com/watch?v=VIDEO_ID"    # max 1080p
ytfast -a "https://www.youtube.com/watch?v=VIDEO_ID"         # audio only, MP3
ytfast -s 1:30 -e 2:45 "https://www.youtube.com/watch?v=VIDEO_ID"  # only 1:30 → 2:45
ytfast -j 8 "https://www.youtube.com/playlist?list=LIST_ID"  # 8 videos at once
```

| Option | What it does | Default |
|---|---|---|
| `-q HEIGHT` | Highest resolution to download (2160, 1080, 720…) | best |
| `-s TIME` / `-e TIME` | Download only part of the video, from start to end (`90`, `1:30`, `1:02:03`) | whole video |
| `-a` | Audio only, saved as MP3 | off |
| `-o DIR` | Output folder | `~/Downloads/ytfast` |
| `-j N` | Videos downloaded at the same time (playlists, channels, several links) | 4 |
| `-c N` | Pieces of each video downloaded at the same time | 16 |

## Online version (nothing to install)

The same app runs as a website anyone can use from a phone or computer. To host your own copy for free on [Render](https://render.com):

1. Sign in to Render with GitHub, then choose **New → Blueprint** and pick this repository. It reads [`render.yaml`](render.yaml) and builds the [`Dockerfile`](Dockerfile).
2. When it's live, put its address (e.g. `https://ytfast-xxxx.onrender.com`) in `SERVER` in [`docs/index.html`](docs/index.html).

Each visitor only sees their own downloads, finished files go straight to the visitor's device and are deleted from the server after an hour, and up to 3 downloads run at once. Limits:

- Free Render servers go to sleep when unused, so the first visit can take about a minute.
- YouTube sometimes blocks downloads from cloud servers ("Sign in to confirm you're not a bot"). If that happens often, you can add a `cookies.txt` as a Render **Secret File** and set `YTFAST_COOKIES_FILE=/etc/secrets/cookies.txt`. Use a spare account for this, because the site may block it.
- Login-only posts (common on Instagram) need the app on your own computer, which can use your browser's login.

Settings (environment variables): `YTFAST_MAX_JOBS` (3), `YTFAST_KEEP_MINUTES` (60), `YTFAST_MAX_FILESIZE` (1500M), `YTFAST_JOB_TIMEOUT` (1200 seconds).

## Why it's fast

- Downloads 16 pieces of each video in parallel.
- Requests long streams in 10 MB chunks, which avoids YouTube's per-connection slowdown.
- Fetches a fresh link automatically if the speed drops below 100 KB/s.
- Downloads several videos of a playlist or channel at once.
- Uses [aria2](https://aria2.github.io/) with 16 connections per file when it's installed.
- Joins video and audio by copying the streams (no re-encoding).
- Remembers what it has downloaded, so re-running on a playlist only fetches new videos.

## Output format

Files are always `.mp4`. At each resolution ytfast prefers H.264 video and AAC audio, which play in QuickTime, Windows, phones and browsers. Above 1080p, YouTube only offers VP9/AV1, so 4K files use those codecs inside MP4.

## Legal

Only download videos you own or have permission to save. Downloading from YouTube may go against its Terms of Service.

## License

MIT
