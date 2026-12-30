FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends curl tmux procps ca-certificates nodejs npm && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 /opt/hop /logs/hop \
    && install -d -o agent -g agent /workspace

# Strictly copy ONLY service/ to root-owned /opt/hop/service and public/ to /workspace/public.
# NEVER COPY tests/ or solution/ into the container image!
COPY service/ /opt/hop/service/
COPY public/tool_contract.json /opt/hop/public/tool_contract.json
COPY public/ /workspace/public/

RUN install -m 0755 /workspace/public/hop_cli.py /usr/local/bin/hop \
    && chmod 0755 /opt/hop/service/start_services.sh

ENV HOP_TASK_ID="m07-fin-02-felix"
ENV HOP_LOG_DIR="/logs/hop"
ENV HOP_SERVICE_URL="http://127.0.0.1:8087"

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=3s --retries=10 CMD ["hop", "ready"]

# HOP-Bench isolated 4-Harness launcher (read-only configs & binaries)
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN install -d -m 0755 /run/hop-gates \
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep", "infinity"]
