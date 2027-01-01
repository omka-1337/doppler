# Keep the Python version the same as in broker/Dockerfile: that is where packages
# for plugins are installed.
FROM python:3.11-slim

WORKDIR /app

# Fonts for images drawn by plugins, in most languages and with emoji. fribidi is
# what Pillow needs to lay out Arabic, Hebrew and Indic text.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        fonts-noto-core fonts-noto-cjk fonts-noto-color-emoji libfribidi0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

CMD ["python", "-m", "dopplerbot.supervisor"]
