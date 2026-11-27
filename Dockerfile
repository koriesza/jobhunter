FROM python:3.11-slim

# Bibliothèques natives nécessaires à WeasyPrint (Pango/Cairo) + polices
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 \
        libffi8 shared-mime-info fonts-dejavu fonts-liberation fonts-noto-core \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Paris

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    # Chromium headless pour le Sourcer (pages carrières rendues en JS)
    && playwright install --with-deps chromium

COPY app ./app
COPY scripts ./scripts
COPY tests ./tests
