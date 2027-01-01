FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends curl tmux procps ca-certificates nodejs npm && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 -o root -g root /opt/synd-escrow /var/lib/synd-escrow /var/log/hop \
    && install -d -m 0755 -o root -g root /run/synd-escrow /run/hop-gates \
    && install -d -o agent -g agent /workspace /workspace/output

COPY service/syndicate_catalog.py /opt/synd-escrow/syndicate_catalog.py
COPY service/escrow_ledger.py /opt/synd-escrow/escrow_ledger.py
COPY service/synd_ipc_daemon.py /opt/synd-escrow/synd_ipc_daemon.py
COPY service/start_services.sh /opt/synd-escrow/start_services.sh
COPY service/synd_cli.py /usr/local/bin/synd-cli
COPY public/ /workspace/public/

RUN chmod 0700 /opt/synd-escrow /var/lib/synd-escrow /var/log/hop \
    && chmod 0600 /opt/synd-escrow/syndicate_catalog.py /opt/synd-escrow/escrow_ledger.py /opt/synd-escrow/synd_ipc_daemon.py \
    && chmod 0755 /opt/synd-escrow/start_services.sh /usr/local/bin/synd-cli \
    && chown root:root /usr/local/bin/synd-cli \
    && chmod -R a+rX /workspace/public

ENV HOP_TASK_ID="m06-fin-05-felix-robot"
ENV SYND_ESCROW_SOCK="/run/synd-escrow/gateway.sock"
ENV HOP_FAULT_INJECTION_MODE="enabled"

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=3s --retries=10 CMD ["synd-cli", "health"]

# HOP-Bench isolated 6-Harness launcher (read-only configs & binaries)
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

ENTRYPOINT ["/opt/synd-escrow/start_services.sh"]
CMD ["sleep", "infinity"]
