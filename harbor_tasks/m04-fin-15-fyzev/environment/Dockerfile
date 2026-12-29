FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/fee_stream/service /var/lib/fee_stream /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/fee_stream /var/lib/fee_stream /var/log/hop \
    && chmod -R 700 /opt/fee_stream /var/lib/fee_stream /var/log/hop

COPY service/fee_stream_svc.py /opt/fee_stream/service/fee_stream_svc.py
COPY service/fee_store.py /opt/fee_stream/service/fee_store.py
COPY service/fee_seed.py /opt/fee_stream/service/fee_seed.py
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/fee_stream /var/lib/fee_stream /var/log/hop \
    && chmod -R 700 /opt/fee_stream /var/lib/fee_stream /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9037/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
