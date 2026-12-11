#!/usr/bin/env bash
# ytfast installer — puts `ytfast` in ~/.local/bin and checks for yt-dlp + ffmpeg.
# Usage: curl -fsSL https://raw.githubusercontent.com/Dheecodes/ytfast/main/install.sh | bash
set -euo pipefail

REPO_RAW="${YTFAST_RAW:-https://raw.githubusercontent.com/Dheecodes/ytfast/main}"
BIN="${YTFAST_BIN:-$HOME/.local/bin}"

say() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*" >&2; }

mkdir -p "$BIN"
say "Installing ytfast to $BIN"
curl -fsSL "$REPO_RAW/ytfast" -o "$BIN/ytfast"
chmod +x "$BIN/ytfast"

# The paste-a-link browser app (`ytfast ui`)
APP="${XDG_DATA_HOME:-$HOME/.local/share}/ytfast"
mkdir -p "$APP"
curl -fsSL "$REPO_RAW/app/app.py" -o "$APP/app.py"
curl -fsSL "$REPO_RAW/app/ui.html" -o "$APP/ui.html"
command -v python3 >/dev/null 2>&1 || warn "python3 is needed for 'ytfast ui'. Install it from https://www.python.org/downloads/"

# yt-dlp: the engine that talks to YouTube
if ! command -v yt-dlp >/dev/null 2>&1 && [ ! -x "$BIN/yt-dlp" ]; then
  say "Installing yt-dlp"
  case "$(uname -s)" in
    Darwin) asset=yt-dlp_macos ;;
    Linux)  asset=yt-dlp_linux ;;
    *)      asset=yt-dlp ;;
  esac
  curl -fsSL "https://github.com/yt-dlp/yt-dlp/releases/latest/download/$asset" -o "$BIN/yt-dlp"
  chmod +x "$BIN/yt-dlp"
fi

# ffmpeg: merges video + audio into one MP4
if ! command -v ffmpeg >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    say "Installing ffmpeg with Homebrew"; brew install ffmpeg
  elif command -v apt-get >/dev/null 2>&1; then
    say "Installing ffmpeg with apt"; sudo apt-get install -y ffmpeg
  else
    warn "ffmpeg not found. Install it (https://ffmpeg.org/download.html) so videos can be merged into MP4."
  fi
fi

# gallery-dl downloads photo posts (Instagram, X, Pinterest, Reddit…)
if ! command -v gallery-dl >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1; then
  say "Installing gallery-dl (for photo posts)"
  python3 -m pip install --user --quiet --upgrade gallery-dl 2>/dev/null \
    || warn "Couldn't install gallery-dl. Photo posts will be limited. Try: python3 -m pip install --user gallery-dl"
  PYBIN=$(python3 -c 'import site,os;print(os.path.join(site.USER_BASE,"bin"))' 2>/dev/null || true)
  [ -n "$PYBIN" ] && [ -x "$PYBIN/gallery-dl" ] && ln -sf "$PYBIN/gallery-dl" "$BIN/gallery-dl"
fi

# aria2c is optional and makes downloads faster still
command -v aria2c >/dev/null 2>&1 || warn "Optional: install aria2 (brew install aria2 / apt install aria2) for even faster downloads."

case ":$PATH:" in
  *":$BIN:"*) ;;
  *) warn "$BIN is not on your PATH. Add this line to ~/.zshrc or ~/.bashrc:"
     echo "    export PATH=\"$BIN:\$PATH\"" ;;
esac

say "Done. Run  ytfast ui  to open the paste-a-link app, or  ytfast  in Terminal."
