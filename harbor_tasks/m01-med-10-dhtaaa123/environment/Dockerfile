FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash agent \
    && mkdir -p /opt/pathology /var/lib/lab /var/log/hop /workspace/public \
    && chown -R root:root /opt/pathology /var/lib/lab /var/log/hop \
    && chmod -R 0700 /opt/pathology /var/lib/lab /var/log/hop \
    && chown -R agent:agent /workspace

COPY service/pathology_daemon.py /opt/pathology/pathology_daemon.py
COPY service/start_services.sh /opt/pathology/start_services.sh
COPY cli/lab-bench /usr/local/bin/lab-bench
COPY public/API_GUIDE.md /workspace/public/API_GUIDE.md

RUN chown -R root:root /opt/pathology /var/lib/lab /var/log/hop \
    && chmod 0700 /opt/pathology /var/lib/lab /var/log/hop \
    && chmod 0600 /opt/pathology/pathology_daemon.py \
    && chmod 0755 /opt/pathology/start_services.sh \
    && chown root:root /usr/local/bin/lab-bench \
    && chmod 0755 /usr/local/bin/lab-bench \
    && chown -R agent:agent /workspace

ENV HOP_TASK_ID="m01-med-10-dhtaaa123" \
    HOP_LOG_DIR="/var/log/hop" \
    LAB_URL="http://127.0.0.1:8792" \
    LAB_DB_PATH="/var/lib/lab/pathology.db"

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
ENTRYPOINT ["/opt/pathology/start_services.sh"]
CMD ["sleep", "infinity"]
