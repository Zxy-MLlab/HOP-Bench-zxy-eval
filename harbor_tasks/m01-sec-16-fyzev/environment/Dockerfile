FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/soc_loop /var/lib/soc_loop /var/log/hop /run/soc-loop /workspace/public \
    && install -d -m 0755 /run/hop-gates \
    && chown -R root:root /opt/soc_loop /var/lib/soc_loop /var/log/hop /run/soc-loop \
    && chmod 0700 /opt/soc_loop /var/lib/soc_loop /var/log/hop \
    && chmod 0755 /run/soc-loop

COPY service/soc_daemon.py /opt/soc_loop/soc_daemon.py
COPY service/soc_cli.py /usr/local/bin/soc-loop
COPY public/SOC_TRIAGE_PLAYBOOK.md /workspace/public/SOC_TRIAGE_PLAYBOOK.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/

RUN chown -R root:root /opt/soc_loop /var/lib/soc_loop /var/log/hop /usr/local/bin/soc-loop /usr/local/bin/entrypoint.sh \
    && chmod 0700 /opt/soc_loop /opt/soc_loop/soc_daemon.py /var/lib/soc_loop /var/log/hop \
    && chmod 0755 /usr/local/bin/soc-loop /usr/local/bin/entrypoint.sh \
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && chown -R agent:agent /workspace \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

ENV HOP_TASK_ID="m01-sec-16-fyzev" \
    HOP_LOG_DIR="/var/log/hop" \
    SOC_LOOP_SOCK="/run/soc-loop/daemon.sock"

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD /usr/local/bin/soc-loop health >/dev/null 2>&1 || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
