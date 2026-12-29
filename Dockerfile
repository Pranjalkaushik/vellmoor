FROM python:3.13-slim
WORKDIR /app
# espeak-ng + mbrola voices (recorded human diphones, Debian non-free): /voice.  nodejs + npm: Claude Code (`claude -p`)
RUN sed -i 's/^Components: main$/Components: main contrib non-free/' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends espeak-ng mbrola mbrola-us1 mbrola-us2 mbrola-us3 mbrola-en1 \
       mbrola-de1 mbrola-de3 mbrola-de5 mbrola-fr4 mbrola-hu1 mbrola-pl1 mbrola-sw2 \
       mbrola-de2 mbrola-de6 mbrola-fr1 mbrola-nl2 mbrola-sw1 \
       pulseaudio-utils nodejs npm ca-certificates \
    && npm install -g @anthropic-ai/claude-code && npm cache clean --force && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# the game runs as your user (make start), so the image-render cache must be writable by anyone
RUN mkdir -p .cache/img && chmod -R a+rwX .cache
ENV TERM=xterm-256color PYTHONUNBUFFERED=1
# saves: type a folder under /saves when the game asks where to save (e.g. /saves/game1)
VOLUME ["/saves"]
CMD ["python", "vellmoor.py"]
