FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/sn_archive/service /var/lib/sn_archive /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/sn_archive /var/lib/sn_archive /var/log/hop \
    && chmod -R 700 /opt/sn_archive /var/lib/sn_archive /var/log/hop

COPY service/sn_daemon.py /opt/sn_archive/service/sn_daemon.py
COPY service/sn_seed.py /opt/sn_archive/service/sn_seed.py
COPY service/sn_archive_cli.py /usr/local/bin/sn-archive
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/sn_archive /var/lib/sn_archive /var/log/hop \
    && chmod -R 700 /opt/sn_archive /var/lib/sn_archive /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/sn-archive

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9033/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
