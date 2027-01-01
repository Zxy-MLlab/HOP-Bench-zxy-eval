FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && install -d -m 0700 -o root -g root /opt/vault_guard /var/lib/vault_guard /var/log/hop \
    && install -d -m 0755 -o root -g root /run/vault_guard /run/hop-gates \
    && install -d -m 1775 -g agent /workspace /workspace/archive

WORKDIR /workspace

COPY public/ /workspace/archive/
COPY service/ /opt/vault_guard/
COPY cli/vaultctl /usr/local/bin/vaultctl
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/vault_guard /var/lib/vault_guard /var/log/hop \
    && chmod 0700 /opt/vault_guard /var/lib/vault_guard /var/log/hop \
    && chmod 0600 /opt/vault_guard/* \
    && chown root:root /usr/local/bin/vaultctl /usr/local/bin/entrypoint.sh \
    && chmod 0755 /usr/local/bin/vaultctl /usr/local/bin/entrypoint.sh \
    && chown -R root:agent /workspace/archive \
    && chmod -R a=rX /workspace/archive \
    && chown agent:agent /workspace && chmod 1775 /workspace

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
