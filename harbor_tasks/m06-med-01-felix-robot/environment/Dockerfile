FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y --no-install-recommends curl tmux procps ca-certificates nodejs npm && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 /opt/adc_service /var/lib/pharmacy /var/log/hop \
    && install -d -m 0755 /opt/adc_cli /run/adc-ipc \
    && install -d -o agent -g agent /workspace

COPY service/ /opt/adc_service/
COPY cli/adc_cli.py /opt/adc_cli/adc_cli.py
COPY public/ /workspace/public/

RUN chmod 0755 /opt/adc_service/start_services.sh /opt/adc_cli /opt/adc_cli/adc_cli.py \
    && ln -sf /opt/adc_cli/adc_cli.py /usr/local/bin/adc-cli \
    && chown -R root:root /opt/adc_service /opt/adc_cli /var/lib/pharmacy /var/log/hop \
    && chmod 0700 /opt/adc_service /var/lib/pharmacy /var/log/hop \
    && chown -R agent:agent /workspace

ENV HOP_TASK_ID="m06-med-01-felix-robot"
ENV HOP_LOG_DIR="/var/log/hop"
ENV ADC_SOCKET_PATH="/run/adc-ipc/adc.sock"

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
ENTRYPOINT ["/opt/adc_service/start_services.sh"]
CMD ["sleep", "infinity"]
