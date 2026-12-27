# syntax=docker/dockerfile:1
FROM node:22-slim AS nodebin

FROM python:3.12-slim-trixie AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    DAFEIYU_DATA=/data \
    DAFEIYU_BASE=/opt/dafeiyu-base \
    DAFEIYU_MEDIA_ROOT=/opt/dafeiyu-media

COPY --from=nodebin /usr/local/bin/node /usr/local/bin/node

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates tzdata tzdata-legacy tini git ffmpeg libheif-examples webp bubblewrap libseccomp2 poppler-utils \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 dafeiyu && groupadd -g 10002 workshop && groupadd -g 10003 media && groupadd -g 10004 document \
    && useradd -u 10001 -g 10001 -m -d /home/dafeiyu dafeiyu \
    && useradd -u 10002 -g 10002 -m -d /home/workshop workshop \
    && useradd -u 10003 -g 10003 -d /nonexistent -s /usr/sbin/nologin media \
    && useradd -u 10004 -g 10004 -d /nonexistent -s /usr/sbin/nologin document \
    && mkdir -p /data /opt/dafeiyu-base /opt/dafeiyu-media/platforms /opt/dafeiyu-media/docker /config \
    && chmod 0711 /data

WORKDIR /opt/dafeiyu-base
COPY . /opt/dafeiyu-base
RUN chmod -R a+rX /opt/dafeiyu-base \
    && cp /opt/dafeiyu-base/docker/media_helper.py /opt/dafeiyu-media/media_helper.py \
    && cp docker/film.py docker/isolation.py /opt/dafeiyu-media/docker/ \
    && cp /opt/dafeiyu-base/platforms/__init__.py /opt/dafeiyu-base/platforms/base.py /opt/dafeiyu-base/platforms/linux.py /opt/dafeiyu-media/platforms/ \
    && chmod -R 0755 /opt/dafeiyu-media \
    && chmod 0644 /opt/dafeiyu-media/media_helper.py /opt/dafeiyu-media/platforms/*.py \
    && python3 -m compileall -q /opt/dafeiyu-base/platforms /opt/dafeiyu-base/docker \
    && chmod 0755 /opt/dafeiyu-base

VOLUME ["/data"]
EXPOSE 18765 18768

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python3", "-B", "-c", "import http.client; from docker.supervisor import _env_port; c = http.client.HTTPConnection('127.0.0.1', _env_port('DAFEIYU_PORT', 18765), timeout=3); c.request('GET', '/healthz'); raise SystemExit(c.getresponse().status != 200)"]

# tini collects the processes that a stopped decoder leaves behind.
ENTRYPOINT ["tini", "--", "python3", "-I", "-B", "/opt/dafeiyu-base/docker/supervisor.py"]
