FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y --no-install-recommends curl tmux procps ca-certificates nodejs npm && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 /opt/hop /logs/hop /var/lib/clearing \
    && install -d -m 0755 /opt/dtcc_cli \
    && install -d -o agent -g agent /workspace

COPY service/ /opt/hop/service/
COPY cli/dtcc_cli.py /opt/dtcc_cli/dtcc_cli.py
COPY public/ /workspace/public/

RUN chmod 0755 /opt/hop/service/start_services.sh /opt/dtcc_cli /opt/dtcc_cli/dtcc_cli.py \
    && ln -sf /opt/dtcc_cli/dtcc_cli.py /usr/local/bin/dtcc-cli \
    && chown -R root:root /opt/hop /opt/dtcc_cli /var/lib/clearing /logs/hop \
    && chmod 0700 /opt/hop /opt/hop/service /var/lib/clearing /logs/hop \
    && chown -R agent:agent /workspace

ENV HOP_TASK_ID="m06-fin-03-felix-robot"
ENV HOP_LOG_DIR="/logs/hop"
ENV CLEARING_URL="http://127.0.0.1:8787"

WORKDIR /workspace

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
