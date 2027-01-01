FROM python:3.12-slim
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq procps tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash agent \
    && mkdir -p /opt/hop /var/log/hop /var/lib/idgov /workspace/public \
    && chown -R root:root /opt/hop /var/log/hop /var/lib/idgov \
    && chmod -R 0700 /opt/hop /var/log/hop /var/lib/idgov \
    && chown -R agent:agent /workspace

COPY service/ /opt/hop/service/
COPY cli/idgov-cli /usr/local/bin/idgov-cli
COPY public/ /workspace/public/

RUN chown -R root:root /opt/hop /var/log/hop /var/lib/idgov \
    && chmod -R 0700 /opt/hop /var/log/hop /var/lib/idgov \
    && chmod 0755 /opt/hop/service/start_services.sh \
    && chown root:root /usr/local/bin/idgov-cli \
    && chmod 0755 /usr/local/bin/idgov-cli \
    && chown -R agent:agent /workspace

ENV HOP_TASK_ID="m01-sec-02-fyzev" \
    HOP_LOG_DIR="/var/log/hop" \
    SERVICE_URL="http://127.0.0.1:8821"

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
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep", "infinity"]
