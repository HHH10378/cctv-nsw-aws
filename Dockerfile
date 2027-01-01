FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Australia/Sydney

RUN apt-get update && apt-get install -y --no-install-recommends tzdata ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home --shell /usr/sbin/nologin collector

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
COPY data ./data
COPY web ./web
COPY config ./config
COPY scripts ./scripts

RUN pip install --no-cache-dir ".[aws,image]" \
    && mkdir -p /var/lib/nsw-cam-archive /app/data/archive \
    && chown -R collector:collector /app /var/lib/nsw-cam-archive

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/healthz')"

USER collector

ENTRYPOINT ["nsw-cam-archive"]
CMD ["verify", "--archive", "/var/lib/nsw-cam-archive"]
