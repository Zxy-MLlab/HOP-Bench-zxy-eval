FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/fw_bucket /var/lib/fw_bucket /var/log/hop /run/hop-gates /workspace/public \
    && chown -R root:root /opt/fw_bucket /var/lib/fw_bucket /var/log/hop \
    && chmod -R 0700 /opt/fw_bucket /var/lib/fw_bucket /var/log/hop \
    && chmod 0755 /run/hop-gates

COPY service/fw_bucket_service.py /opt/fw_bucket/fw_bucket_service.py
COPY cli/fw-bucket-cli /usr/local/bin/fw-bucket-cli
COPY public/FW_BUCKET_API_SPEC.md /workspace/public/FW_BUCKET_API_SPEC.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/fw_bucket /var/lib/fw_bucket /var/log/hop \
    && chmod 0700 /opt/fw_bucket /var/lib/fw_bucket /var/log/hop \
    && chmod 0700 /opt/fw_bucket/fw_bucket_service.py \
    && chown root:root /usr/local/bin/fw-bucket-cli /usr/local/bin/entrypoint.sh \
    && chmod 0755 /usr/local/bin/fw-bucket-cli /usr/local/bin/entrypoint.sh \
    && chown -R agent:agent /workspace

COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/desk-harness \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=20 CMD /usr/local/bin/fw-bucket-cli health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
