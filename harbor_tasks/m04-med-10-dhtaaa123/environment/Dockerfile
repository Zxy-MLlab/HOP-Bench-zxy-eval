FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/dial_stream/service /var/lib/dial_stream /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/dial_stream /var/lib/dial_stream /var/log/hop \
    && chmod -R 700 /opt/dial_stream /var/lib/dial_stream /var/log/hop

COPY service/dial_daemon.py /opt/dial_stream/service/dial_daemon.py
COPY service/dial_seed.py /opt/dial_stream/service/dial_seed.py
COPY service/dial_stream_cli.py /usr/local/bin/dial-stream
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/dial_stream /var/lib/dial_stream /var/log/hop \
    && chmod -R 700 /opt/dial_stream /var/lib/dial_stream /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/dial-stream

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9042/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
