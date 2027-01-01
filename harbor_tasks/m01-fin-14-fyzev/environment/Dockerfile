FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 -o root -g root /opt/hop /opt/hop/service /var/lib/grants_wal /var/log/hop \
    && install -d -m 0755 /run/hop-gates \
    && install -d -o agent -g agent /workspace /workspace/public

COPY service/ /opt/hop/service/
COPY cli/grants-ctl /usr/local/bin/grants-ctl
COPY public/ /workspace/public/
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/

RUN chown -R root:root /opt/hop /var/lib/grants_wal /var/log/hop \
    && chmod -R 0700 /opt/hop /var/lib/grants_wal /var/log/hop \
    && chmod 0755 /opt/hop/service/start_services.sh \
    && chown root:root /usr/local/bin/grants-ctl && chmod 0755 /usr/local/bin/grants-ctl \
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && chown -R agent:agent /workspace \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

ENV HOP_TASK_ID="m01-fin-14-fyzev" \
    HOP_LOG_DIR="/var/log/hop" \
    GRANTS_URL="http://127.0.0.1:8791" \
    GRANTS_WAL_DIR="/var/lib/grants_wal"

WORKDIR /workspace
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep", "infinity"]
