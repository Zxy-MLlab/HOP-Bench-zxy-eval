FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/cdn_tls/service /var/lib/cdn_tls /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/cdn_tls /var/lib/cdn_tls /var/log/hop \
    && chmod -R 700 /opt/cdn_tls /var/lib/cdn_tls /var/log/hop

COPY service/tls_data.py /opt/cdn_tls/service/tls_data.py
COPY service/tls_daemon.py /opt/cdn_tls/service/tls_daemon.py
COPY service/cdn_tls_cli.py /usr/local/bin/cdn-tls
COPY public/CDN_TLS_ROLLOUT_SPEC.md /workspace/public/CDN_TLS_ROLLOUT_SPEC.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/cdn_tls /var/lib/cdn_tls /var/log/hop \
    && chmod -R 700 /opt/cdn_tls /var/lib/cdn_tls /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/cdn-tls

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8994/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
