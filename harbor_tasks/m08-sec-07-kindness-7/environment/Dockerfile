FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/patch_ring/service /var/lib/patch_ring /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/patch_ring /var/lib/patch_ring /var/log/hop \
    && chmod -R 700 /opt/patch_ring /var/lib/patch_ring /var/log/hop

COPY service/patch_ring_data.py /opt/patch_ring/service/patch_ring_data.py
COPY service/patch_ring_server.py /opt/patch_ring/service/patch_ring_server.py
COPY public/PATCH_RING_RUNBOOK.md /workspace/public/PATCH_RING_RUNBOOK.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/patch_ring /var/lib/patch_ring /var/log/hop \
    && chmod -R 700 /opt/patch_ring /var/lib/patch_ring /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8987/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
