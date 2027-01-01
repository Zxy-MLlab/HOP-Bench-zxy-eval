FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends curl tmux procps ca-certificates nodejs npm && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -o root -g root -m 0700 /opt/blood_bank /var/lib/blood_bank /var/log/hop \
    && install -d -o root -g root -m 0755 /run/blood-bank /run/hop-gates \
    && install -d -o agent -g agent /workspace

COPY service/ /opt/blood_bank/
COPY bin/blood-cli /usr/local/bin/blood-cli
COPY public/ /workspace/public/

RUN chown -R root:root /opt/blood_bank /var/lib/blood_bank /var/log/hop /usr/local/bin/blood-cli \
    && chmod 0700 /opt/blood_bank /var/lib/blood_bank /var/log/hop \
    && chmod 0755 /usr/local/bin/blood-cli /opt/blood_bank/start_services.sh \
    && chown -R agent:agent /workspace \
    && chmod -R a+rX /workspace/public

ENV HOP_TASK_ID="m06-med-04-felix-robot"
ENV HOP_LOG_DIR="/var/log/hop"
ENV BLOOD_BANK_SOCK="/run/blood-bank/lis.sock"

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=3s --retries=10 CMD ["blood-cli", "ready"]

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
ENTRYPOINT ["/opt/blood_bank/start_services.sh"]
CMD ["sleep", "infinity"]
