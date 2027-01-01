FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/debt_loop /var/lib/debt_loop /var/log/hop /workspace/public \
    && chown -R root:root /opt/debt_loop /var/lib/debt_loop /var/log/hop \
    && chmod -R 700 /opt/debt_loop /var/lib/debt_loop /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/auction_server.py /opt/debt_loop/auction_server.py
COPY cli/sov-desk /usr/local/bin/sov-desk
COPY public/AUCTION_DESK_RUNBOOK.md /workspace/public/AUCTION_DESK_RUNBOOK.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/debt_loop /var/lib/debt_loop /var/log/hop \
    && chmod -R 700 /opt/debt_loop /var/lib/debt_loop /var/log/hop \
    && chown root:root /usr/local/bin/sov-desk /usr/local/bin/entrypoint.sh \
    && chmod 0755 /usr/local/bin/sov-desk /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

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
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9001/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
