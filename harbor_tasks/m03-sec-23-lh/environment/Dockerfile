FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/kmsrot/service /var/lib/kmsrot /var/log/hop /run/kms-custody /run/hop-gates /workspace/public /workspace/work \
    && chown -R root:root /opt/kmsrot /var/lib/kmsrot /var/log/hop /run/kms-custody /run/hop-gates \
    && chmod 700 /opt/kmsrot /opt/kmsrot/service /var/lib/kmsrot /var/log/hop \
    && chmod 755 /run/kms-custody /run/hop-gates

COPY service/vault_catalog.py /opt/kmsrot/service/vault_catalog.py
COPY service/custody_store.py /opt/kmsrot/service/custody_store.py
COPY service/kmsd.py /opt/kmsrot/service/kmsd.py
COPY service/kmsctl.py /usr/local/bin/kmsctl
COPY public/ /workspace/public/
COPY harness_config/ /workspace/public/harness_config/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown root:root /usr/local/bin/entrypoint.sh /usr/local/bin/kmsctl \
        /opt/kmsrot/service/vault_catalog.py /opt/kmsrot/service/custody_store.py /opt/kmsrot/service/kmsd.py \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/kmsctl \
    && chmod 700 /opt/kmsrot/service/vault_catalog.py /opt/kmsrot/service/custody_store.py /opt/kmsrot/service/kmsd.py \
    && chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD /usr/local/bin/kmsctl health >/dev/null || exit 1

# HOP-Bench isolated Harness launcher (read-only configs & binaries)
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
