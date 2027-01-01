FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOP_TASK_ID="m01-fin-18-renpeng" \
    HOP_LOG_DIR="/var/log/hop" \
    REFUND_URL="http://127.0.0.1:8792" \
    REFUND_DB_PATH="/var/lib/refund-desk/clearing.db"

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash agent \
    && install -d -o root -g root -m 0700 /opt/refund-desk /var/log/hop /var/lib/refund-desk \
    && install -d -m 0755 /run/hop-gates \
    && install -d -o agent -g agent /workspace

COPY service/ /opt/refund-desk/service/
COPY cli/refund-desk /usr/local/bin/refund-desk
COPY public/ /workspace/public/
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/

RUN chown -R root:root /opt/refund-desk /var/log/hop /var/lib/refund-desk /usr/local/bin/refund-desk \
    && chmod 0700 /opt/refund-desk /var/log/hop /var/lib/refund-desk \
    && chmod 0755 /opt/refund-desk/service/start_services.sh /usr/local/bin/refund-desk \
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
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8792/health >/dev/null || exit 1
ENTRYPOINT ["/opt/refund-desk/service/start_services.sh"]
CMD ["sleep", "infinity"]
