FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/rad_stream/service /var/lib/rad_stream /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/rad_stream /var/lib/rad_stream /var/log/hop \
    && chmod -R 700 /opt/rad_stream /var/lib/rad_stream /var/log/hop

COPY service/rad_stream_svc.py /opt/rad_stream/service/rad_stream_svc.py
COPY service/rad_archive_engine.py /opt/rad_stream/service/rad_archive_engine.py
COPY service/rad_seed.py /opt/rad_stream/service/rad_seed.py
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/rad_stream /var/lib/rad_stream /var/log/hop \
    && chmod -R 700 /opt/rad_stream /var/lib/rad_stream /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9045/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
