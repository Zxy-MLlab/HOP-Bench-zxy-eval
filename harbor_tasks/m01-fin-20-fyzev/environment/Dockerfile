FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOP_TASK_ID="m01-fin-20-fyzev" \
    HOP_LOG_DIR="/var/log/hop" \
    CARBON_SOCK="/run/carbon-clearing/registry.sock"

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/carbon_clearing /var/lib/carbon_clearing /var/log/hop /workspace/public /run/carbon-clearing \
    && chown -R root:root /opt/carbon_clearing /var/lib/carbon_clearing /var/log/hop \
    && chmod -R 0700 /opt/carbon_clearing /var/lib/carbon_clearing /var/log/hop \
    && chmod 0755 /run/carbon-clearing \
    && chown -R agent:agent /workspace

COPY service/clearing_daemon.py /opt/carbon_clearing/clearing_daemon.py
COPY cli/carbon-cli /usr/local/bin/carbon-cli
COPY public/CARBON_CLEARING_RUNBOOK.md /workspace/public/CARBON_CLEARING_RUNBOOK.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/carbon_clearing /var/lib/carbon_clearing /var/log/hop \
    && chmod -R 0700 /opt/carbon_clearing /var/lib/carbon_clearing /var/log/hop \
    && chown root:root /usr/local/bin/carbon-cli /usr/local/bin/entrypoint.sh \
    && chmod 0755 /usr/local/bin/carbon-cli /usr/local/bin/entrypoint.sh \
    && chown -R agent:agent /workspace

RUN install -d -m 0755 /run/hop-gates
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD /usr/local/bin/carbon-cli health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
