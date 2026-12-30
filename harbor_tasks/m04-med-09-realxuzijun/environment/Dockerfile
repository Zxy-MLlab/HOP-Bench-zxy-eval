FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/imm_stream/service /var/lib/imm_stream /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/imm_stream /var/lib/imm_stream /var/log/hop \
    && chmod -R 700 /opt/imm_stream /var/lib/imm_stream /var/log/hop

COPY service/imm_stream_svc.py /opt/imm_stream/service/imm_stream_svc.py
COPY service/imm_engine.py /opt/imm_stream/service/imm_engine.py
COPY service/imm_seed.py /opt/imm_stream/service/imm_seed.py
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/imm_stream /var/lib/imm_stream /var/log/hop \
    && chmod -R 700 /opt/imm_stream /var/lib/imm_stream /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9041/health >/dev/null || exit 1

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
