FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/vault_close/service /var/lib/vault_close /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/vault_close /var/lib/vault_close /var/log/hop \
    && chmod -R 700 /opt/vault_close /var/lib/vault_close /var/log/hop

COPY service/vault_data.py /opt/vault_close/service/vault_data.py
COPY service/vault_daemon.py /opt/vault_close/service/vault_daemon.py
COPY service/vault_close_cli.py /usr/local/bin/vault-close
COPY public/NARCOTIC_VAULT_SOP.md /workspace/public/NARCOTIC_VAULT_SOP.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/vault_close /var/lib/vault_close /var/log/hop \
    && chmod -R 700 /opt/vault_close /var/lib/vault_close /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/vault-close

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8992/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
