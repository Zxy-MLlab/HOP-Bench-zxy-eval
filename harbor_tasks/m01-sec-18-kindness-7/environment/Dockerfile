FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOP_TASK_ID="m01-sec-18-kindness-7" \
    HOP_LOG_DIR="/var/log/hop" \
    VAULT_DB_PATH="/var/lib/vault_audit/audit.db" \
    SERVICE_URL="http://127.0.0.1:8781"

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && install -d -m 0700 -o root -g root /opt/vault_audit /var/log/hop /var/lib/vault_audit \
    && install -d -m 0755 -o root -g root /run/hop-gates \
    && install -d -m 0755 -o agent -g agent /workspace /workspace/public

COPY --chown=root:root service/ /opt/vault_audit/
COPY --chown=root:root public/vault_cli.py /usr/local/bin/vault-audit
COPY --chown=agent:agent public/TOOL_GUIDE.md /workspace/public/TOOL_GUIDE.md
COPY --chown=root:root harness_config/ /opt/harness_config/
COPY --chown=root:root launcher/ /opt/hop-harness/

RUN chmod 0700 /opt/vault_audit \
    && chmod 0600 /opt/vault_audit/*.py /opt/vault_audit/*.json \
    && chmod 0755 /opt/vault_audit/start_services.sh /usr/local/bin/vault-audit \
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=3s CMD ["vault-audit", "ready"]
ENTRYPOINT ["/opt/vault_audit/start_services.sh"]
CMD ["sleep", "infinity"]
