FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1
RUN apt-get -o Acquire::Retries=3 update \
 && apt-get install -y --no-install-recommends bash ca-certificates jq procps sqlite3 \
 && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
 && mkdir -p /opt/chart_scan /var/lib/chart_scan /var/log/hop /run/chart_scan /run/hop-gates /workspace/public \
 && chown -R root:root /opt/chart_scan /var/lib/chart_scan /var/log/hop \
 && chmod -R 0700 /opt/chart_scan /var/lib/chart_scan /var/log/hop \
 && chmod 0755 /run/chart_scan /run/hop-gates

COPY service/scan_socketd.py /opt/chart_scan/scan_socketd.py
COPY service/start_services.sh /opt/chart_scan/start_services.sh
COPY cli/chart-scan-cli /usr/local/bin/chart-scan-cli
COPY public/CHART_SCAN_CLI_REFERENCE.md /workspace/public/CHART_SCAN_CLI_REFERENCE.md

RUN chown -R root:root /opt/chart_scan /var/lib/chart_scan /var/log/hop \
 && chmod 0700 /opt/chart_scan /var/lib/chart_scan /var/log/hop \
 && chmod 0700 /opt/chart_scan/scan_socketd.py \
 && chmod 0755 /opt/chart_scan/start_services.sh \
 && chown root:root /usr/local/bin/chart-scan-cli \
 && chmod 0755 /usr/local/bin/chart-scan-cli \
 && chown -R agent:agent /workspace

COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
 && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
 && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
 && ln -sf /opt/hop-harness/launch.py /usr/local/bin/desk-harness \
 && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
 && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
 && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

WORKDIR /workspace
HEALTHCHECK --interval=1s --timeout=3s --retries=30 CMD /usr/local/bin/chart-scan-cli health >/dev/null || exit 1
ENTRYPOINT ["/opt/chart_scan/start_services.sh"]
CMD ["sleep", "infinity"]
