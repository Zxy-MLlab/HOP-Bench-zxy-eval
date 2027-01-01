FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/dep_loop /var/lib/dep_loop /var/log/hop /workspace/public /run/dep_patch \
    && chown -R root:root /opt/dep_loop /var/lib/dep_loop /var/log/hop \
    && chmod -R 700 /opt/dep_loop /var/lib/dep_loop /var/log/hop \
    && chmod 0755 /run/dep_patch

RUN chown -R agent:agent /workspace

COPY service/dep_socketd.py /opt/dep_loop/dep_socketd.py
COPY cli/dep-wave /usr/local/bin/dep-wave
COPY public/DEP_PATCH_SPEC.md /workspace/public/DEP_PATCH_SPEC.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/dep_loop /var/lib/dep_loop /var/log/hop \
    && chmod -R 700 /opt/dep_loop /var/lib/dep_loop /var/log/hop \
    && chown root:root /usr/local/bin/dep-wave /usr/local/bin/entrypoint.sh \
    && chmod 0755 /usr/local/bin/dep-wave /usr/local/bin/entrypoint.sh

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
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD /usr/local/bin/dep-wave health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
