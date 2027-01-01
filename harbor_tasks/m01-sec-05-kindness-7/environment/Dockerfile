FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOP_LOG_DIR=/var/log/hop

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/exc_gov /var/lib/exc_gov /var/log/hop /run/exc-gov /run/hop-gates /workspace/public \
    && chown -R root:root /opt/exc_gov /var/lib/exc_gov /var/log/hop /run/exc-gov \
    && chmod 0700 /opt/exc_gov /var/lib/exc_gov /var/log/hop \
    && chmod 0755 /run/exc-gov /run/hop-gates \
    && chown -R agent:agent /workspace

COPY service/exc_governor.py /opt/exc_gov/exc_governor.py
COPY service/start_services.sh /opt/exc_gov/start_services.sh
COPY cli/exc-ctl /usr/local/bin/exc-ctl
COPY public/EXCEPTION_CLI_GUIDE.md /workspace/public/EXCEPTION_CLI_GUIDE.md

RUN chown -R root:root /opt/exc_gov /var/lib/exc_gov /var/log/hop \
    && chmod 0700 /opt/exc_gov /var/lib/exc_gov /var/log/hop \
    && chmod 0755 /opt/exc_gov/start_services.sh \
    && chmod 0600 /opt/exc_gov/exc_governor.py \
    && chown root:root /usr/local/bin/exc-ctl \
    && chmod 0755 /usr/local/bin/exc-ctl \
    && chown -R agent:agent /workspace \
    && chmod -R a+rX /workspace/public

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
HEALTHCHECK --interval=2s --timeout=3s --retries=15 CMD ["exc-ctl", "ready"]
ENTRYPOINT ["/opt/exc_gov/start_services.sh"]
CMD ["sleep", "infinity"]
