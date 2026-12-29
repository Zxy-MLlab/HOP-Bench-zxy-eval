FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/whr_stream/service /var/lib/whr_stream /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/whr_stream /var/lib/whr_stream /var/log/hop \
    && chmod -R 700 /opt/whr_stream /var/lib/whr_stream /var/log/hop

COPY service/whr_daemon.py /opt/whr_stream/service/whr_daemon.py
COPY service/whr_seed.py /opt/whr_stream/service/whr_seed.py
COPY service/whr_stream_cli.py /usr/local/bin/whr-stream
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/whr_stream /var/lib/whr_stream /var/log/hop \
    && chmod -R 700 /opt/whr_stream /var/lib/whr_stream /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/whr-stream

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9038/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
