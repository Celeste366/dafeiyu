# syntax=docker/dockerfile:1
FROM python:3.12-slim-trixie AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/usr/local/bin:/usr/bin:/bin" \
    DAFEIYU_DATA=/data \
    DAFEIYU_BASE=/opt/dafeiyu-base

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl git ffmpeg libheif-examples webp bubblewrap \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 dafeiyu && groupadd -g 10002 workshop && groupadd -g 10003 media \
    && useradd -u 10001 -g 10001 -m -d /home/dafeiyu dafeiyu \
    && useradd -u 10002 -g 10002 -m -d /home/workshop workshop \
    && useradd -u 10003 -g 10003 -d /nonexistent -s /usr/sbin/nologin media \
    && mkdir -p /data /opt/dafeiyu-base /config \
    && chmod 0711 /data

WORKDIR /opt/dafeiyu-base
COPY . /opt/dafeiyu-base
RUN chmod -R a+rX /opt/dafeiyu-base \
    && python3 -m compileall -q /opt/dafeiyu-base/platforms /opt/dafeiyu-base/docker \
    && rm -rf /opt/dafeiyu-base/.git \
    && chmod 0755 /opt/dafeiyu-base

VOLUME ["/data"]
EXPOSE 18765 18768

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python3 -c "import http.client,sys; c=http.client.HTTPConnection('127.0.0.1',18765,timeout=3); c.request('GET','/healthz'); sys.exit(0 if c.getresponse().status==200 else 1)"

ENTRYPOINT ["python3", "-I", "-B", "/opt/dafeiyu-base/docker/supervisor.py"]
