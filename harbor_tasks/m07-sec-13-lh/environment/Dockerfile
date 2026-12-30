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

# HOP-Bench isolated 4-Harness launcher (read-only configs & binaries)
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN install -d -m 0755 /run/hop-gates \
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
