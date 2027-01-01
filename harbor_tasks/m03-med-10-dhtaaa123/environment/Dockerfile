FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/pharm_disp /var/lib/pharm_disp /var/log/hop /workspace/public \
    && chown -R root:root /opt/pharm_disp /var/lib/pharm_disp /var/log/hop \
    && chmod -R 700 /opt/pharm_disp /var/lib/pharm_disp /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/dispensary_server.py /opt/pharm_disp/dispensary_server.py
COPY cli/pharm-ctl /usr/local/bin/pharm-ctl
COPY public/PHARMACY_DISPENSER_MANUAL.md /workspace/public/PHARMACY_DISPENSER_MANUAL.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/pharm_disp /var/lib/pharm_disp /var/log/hop \
    && chmod -R 700 /opt/pharm_disp /var/lib/pharm_disp /var/log/hop \
    && chmod 0755 /usr/local/bin/pharm-ctl /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8972/health >/dev/null || exit 1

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
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
