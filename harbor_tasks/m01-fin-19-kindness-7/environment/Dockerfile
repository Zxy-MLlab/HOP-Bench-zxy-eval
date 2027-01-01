FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOP_TASK_ID="m01-fin-19-kindness-7" \
    HOP_LOG_DIR="/var/log/hop" \
    DISPUTE_WAL_DIR="/var/lib/dispute-desk" \
    DISPUTE_URL="http://127.0.0.1:8794"

RUN apt-get update && apt-get install -y --no-install-recommends curl procps ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 /opt/dispute-desk /var/log/hop /var/lib/dispute-desk \
    && install -d -m 0755 /run/hop-gates \
    && install -d -o agent -g agent /workspace

COPY service/ /opt/dispute-desk/service/
COPY service/waterfall_cli.py /usr/local/bin/waterfall-cli
COPY public/DISPUTE_API.md /workspace/public/DISPUTE_API.md
COPY public/POOL_POLICY.md /workspace/public/POOL_POLICY.md
COPY public/inbox/ /workspace/inbox/
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/

RUN chmod -R 0700 /opt/dispute-desk /var/lib/dispute-desk /var/log/hop \
    && chmod 0755 /opt/dispute-desk/service/start_services.sh \
    && chown root:root /usr/local/bin/waterfall-cli \
    && chmod 0755 /usr/local/bin/waterfall-cli \
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py /workspace/inbox \
    && chmod 0444 /workspace/inbox/refund_batch.csv \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && chown -R agent:agent /workspace/public \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

WORKDIR /workspace
ENTRYPOINT ["/opt/dispute-desk/service/start_services.sh"]
CMD ["sleep", "infinity"]
