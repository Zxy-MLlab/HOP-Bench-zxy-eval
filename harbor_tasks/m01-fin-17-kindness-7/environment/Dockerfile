FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOP_TASK_ID="m01-fin-17-kindness-7" \
    HOP_LOG_DIR="/var/log/hop" \
    SERVICE_URL="http://127.0.0.1:8717" \
    WIRE_DB_PATH="/var/lib/wire-desk/wires.db"

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 -o root -g root /opt/wire-desk /var/lib/wire-desk /var/log/hop \
    && install -d -m 0755 -o root -g root /run/hop-gates \
    && install -d -m 0755 -o agent -g agent /workspace /workspace/public

COPY service/ /opt/wire-desk/service/
COPY cli/wire-desk-cli /usr/local/bin/wire-desk-cli
COPY public/ /workspace/public/
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/

RUN chown -R root:root /opt/wire-desk /var/lib/wire-desk /var/log/hop /usr/local/bin/wire-desk-cli \
    && chmod 0700 /opt/wire-desk /opt/wire-desk/service /var/lib/wire-desk /var/log/hop \
    && chmod 0600 /opt/wire-desk/service/wire_http_service.py \
    && chmod 0755 /opt/wire-desk/service/start_services.sh /usr/local/bin/wire-desk-cli \
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && chown -R agent:agent /workspace \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8717/health >/dev/null || exit 1
ENTRYPOINT ["/opt/wire-desk/service/start_services.sh"]
CMD ["sleep", "infinity"]
