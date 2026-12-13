# ytfast online server: the paste-a-link app for anyone, nothing to install.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*
# yt-dlp needs a JavaScript runtime for YouTube
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
# Newest downloaders on every build (sites change often; redeploy to update)
RUN pip install --no-cache-dir -U "yt-dlp[default]" gallery-dl

RUN useradd --create-home ytfast
WORKDIR /app
COPY app/app.py app/ui.html ./
USER ytfast

ENV YTFAST_PUBLIC=1 \
    YTFAST_OUT=/tmp/ytfast \
    PORT=8080 \
    PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python3", "app.py"]
