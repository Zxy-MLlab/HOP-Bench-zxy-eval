FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/clr2pc/service /opt/clr2pc_cli /var/lib/clr2pc /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/clr2pc /opt/clr2pc_cli /var/lib/clr2pc /var/log/hop \
    && chmod -R 700 /opt/clr2pc /var/lib/clr2pc /var/log/hop

COPY service/clearing_2pc_daemon.py /opt/clr2pc/service/clearing_2pc_daemon.py
COPY service/clearing_batch.py /opt/clr2pc/service/clearing_batch.py
COPY cli/clr_cli.py /opt/clr2pc_cli/clr_cli.py
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 700 /opt/clr2pc/service/clearing_2pc_daemon.py /opt/clr2pc/service/clearing_batch.py \
    && chmod 0755 /opt/clr2pc_cli /opt/clr2pc_cli/clr_cli.py /usr/local/bin/entrypoint.sh \
    && ln -sf /opt/clr2pc_cli/clr_cli.py /usr/local/bin/clr-cli

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8963/health >/dev/null || exit 1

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
