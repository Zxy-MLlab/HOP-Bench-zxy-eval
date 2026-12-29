FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/mesh_pub/service /var/lib/mesh_pub /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/mesh_pub /var/lib/mesh_pub /var/log/hop \
    && chmod -R 700 /opt/mesh_pub /var/lib/mesh_pub /var/log/hop

COPY service/mesh_data.py /opt/mesh_pub/service/mesh_data.py
COPY service/mesh_daemon.py /opt/mesh_pub/service/mesh_daemon.py
COPY service/mesh_pub_cli.py /usr/local/bin/mesh-pub
COPY public/MTLS_MESH_PUBLISH_RUNBOOK.md /workspace/public/MTLS_MESH_PUBLISH_RUNBOOK.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/mesh_pub /var/lib/mesh_pub /var/log/hop \
    && chmod -R 700 /opt/mesh_pub /var/lib/mesh_pub /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/mesh-pub

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8998/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
