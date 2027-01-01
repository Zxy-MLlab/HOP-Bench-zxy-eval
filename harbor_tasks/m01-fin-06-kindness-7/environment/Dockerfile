FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 -o root -g root /opt/fx_clear /var/lib/fx_clear /var/log/hop \
    && install -d -m 0755 -o root -g root /run/fx-clear /run/hop-gates \
    && install -d -m 0755 -o agent -g agent /workspace /workspace/public

COPY service/fx_daemon.py /opt/fx_clear/fx_daemon.py
COPY service/start_services.sh /opt/fx_clear/start_services.sh
COPY cli/fx-clear /usr/local/bin/fx-clear
COPY public/CLI_GUIDE.md /workspace/public/CLI_GUIDE.md
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/

RUN chown -R root:root /opt/fx_clear /var/lib/fx_clear /var/log/hop /usr/local/bin/fx-clear \
    && chmod 0700 /opt/fx_clear /opt/fx_clear/fx_daemon.py /var/lib/fx_clear /var/log/hop \
    && chmod 0755 /opt/fx_clear/start_services.sh /usr/local/bin/fx-clear \
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && chown -R agent:agent /workspace \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

ENV HOP_TASK_ID="m01-fin-06-kindness-7" \
    HOP_LOG_DIR="/var/log/hop" \
    FX_CLEAR_SOCK="/run/fx-clear/daemon.sock"

WORKDIR /workspace
ENTRYPOINT ["/opt/fx_clear/start_services.sh"]
CMD ["sleep", "infinity"]
