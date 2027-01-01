FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 -o root -g root /opt/fx_pool /var/lib/fx_pool /var/log/hop \
    && install -d -m 0755 /run/hop-gates /run/fx-pool \
    && install -d -o agent -g agent /workspace /workspace/public

COPY service/fx_daemon.py /opt/fx_pool/fx_daemon.py
COPY service/start_services.sh /opt/fx_pool/start_services.sh
COPY cli/fx-pool /usr/local/bin/fx-pool
COPY public/FX_CLI_REFERENCE.md /workspace/public/FX_CLI_REFERENCE.md
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/

RUN chown -R root:root /opt/fx_pool /var/lib/fx_pool /var/log/hop \
    && chmod 0700 /opt/fx_pool /var/lib/fx_pool /var/log/hop \
    && chmod 0700 /opt/fx_pool/fx_daemon.py \
    && chmod 0755 /opt/fx_pool/start_services.sh /usr/local/bin/fx-pool \
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && chown -R agent:agent /workspace \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

ENV HOP_TASK_ID="m01-fin-15-fyzev" \
    HOP_LOG_DIR="/var/log/hop" \
    FX_POOL_SOCKET="/run/fx-pool/fx_rpc.sock"

WORKDIR /workspace
ENTRYPOINT ["/opt/fx_pool/start_services.sh"]
CMD ["sleep", "infinity"]
