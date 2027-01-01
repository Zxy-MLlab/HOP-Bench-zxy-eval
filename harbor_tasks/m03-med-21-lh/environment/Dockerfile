FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/rxdea/service /var/lib/rxdea /var/log/hop /run/rxdea /workspace/public /workspace/work \
    && chown -R root:root /opt/rxdea /var/lib/rxdea /var/log/hop /run/rxdea \
    && chmod -R 700 /opt/rxdea /var/lib/rxdea /var/log/hop \
    && chmod 755 /run/rxdea

RUN chown -R agent:agent /workspace

COPY service/dea_vault_daemon.py /opt/rxdea/service/dea_vault_daemon.py
COPY service/dea_schedule.py /opt/rxdea/service/dea_schedule.py
COPY cli/rxdea-cli /usr/local/bin/rxdea-cli
COPY public/ /workspace/public/
COPY harness_config/ /workspace/public/harness_config/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown root:root /usr/local/bin/entrypoint.sh /usr/local/bin/rxdea-cli \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/rxdea-cli \
    && chmod 700 /opt/rxdea/service/dea_vault_daemon.py /opt/rxdea/service/dea_schedule.py

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD rxdea-cli health >/dev/null || exit 1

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
