FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/bld_stream/service /var/lib/bld_stream /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/bld_stream /var/lib/bld_stream /var/log/hop \
    && chmod -R 700 /opt/bld_stream /var/lib/bld_stream /var/log/hop

COPY service/bld_daemon.py /opt/bld_stream/service/bld_daemon.py
COPY service/bld_pipeline.py /opt/bld_stream/service/bld_pipeline.py
COPY service/bld_seed.py /opt/bld_stream/service/bld_seed.py
COPY service/bld_stream_cli.py /usr/local/bin/bld-stream
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/bld_stream /var/lib/bld_stream /var/log/hop \
    && chmod -R 700 /opt/bld_stream /var/lib/bld_stream /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/bld-stream

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9044/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
