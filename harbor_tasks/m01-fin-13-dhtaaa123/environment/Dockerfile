FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/cat_reins /var/lib/cat_reins /var/log/hop /run/cat_reins /workspace/public \
    && chown -R root:root /opt/cat_reins /var/lib/cat_reins /var/log/hop /run/cat_reins \
    && chmod -R 700 /opt/cat_reins /var/lib/cat_reins /var/log/hop \
    && chmod 0755 /run/cat_reins

RUN chown -R agent:agent /workspace

COPY service/cat_reins_server.py /opt/cat_reins/cat_reins_server.py
COPY cli/cat-reins /usr/local/bin/cat-reins
COPY public/CAT_REINS_CLI.md /workspace/public/CAT_REINS_CLI.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/cat_reins /var/lib/cat_reins /var/log/hop \
    && chmod -R 700 /opt/cat_reins /var/lib/cat_reins /var/log/hop \
    && chown root:root /usr/local/bin/cat-reins /usr/local/bin/entrypoint.sh \
    && chmod 0755 /usr/local/bin/cat-reins /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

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
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD /usr/local/bin/cat-reins health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
