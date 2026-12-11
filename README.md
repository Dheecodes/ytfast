# ytfast ⚡

**Website:** https://dheecodes.github.io/ytfast/

A fast YouTube downloader for the command line, built on [yt-dlp](https://github.com/yt-dlp/yt-dlp). Videos are saved as MP4 files that play everywhere.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/Dheecodes/ytfast/main/install.sh | bash
```

This installs `ytfast` (plus `yt-dlp` if you don't have it) in `~/.local/bin`. It also needs **ffmpeg**, which the installer adds with Homebrew or apt when it can.

## Usage

```bash
ytfast                                                       # asks you to paste a link
ytfast "https://www.youtube.com/watch?v=VIDEO_ID"            # best quality, MP4
ytfast -q 1080 "https://www.youtube.com/watch?v=VIDEO_ID"    # max 1080p
ytfast -a "https://www.youtube.com/watch?v=VIDEO_ID"         # audio only, MP3
ytfast -j 8 "https://www.youtube.com/playlist?list=LIST_ID"  # 8 videos at once
```

| Option | What it does | Default |
|---|---|---|
| `-q HEIGHT` | Highest resolution to download (2160, 1080, 720…) | best |
| `-a` | Audio only, saved as MP3 | off |
| `-o DIR` | Output folder | `~/Downloads/ytfast` |
| `-j N` | Videos downloaded at the same time (playlists, channels, several links) | 4 |
| `-c N` | Pieces of each video downloaded at the same time | 16 |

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
