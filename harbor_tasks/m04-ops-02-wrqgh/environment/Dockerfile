FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/k8s_stream/service /var/lib/k8s_stream /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/k8s_stream /var/lib/k8s_stream /var/log/hop \
    && chmod -R 700 /opt/k8s_stream /var/lib/k8s_stream /var/log/hop

COPY service/k8s_daemon.py /opt/k8s_stream/service/k8s_daemon.py
COPY service/k8s_store.py /opt/k8s_stream/service/k8s_store.py
COPY service/k8s_seed.py /opt/k8s_stream/service/k8s_seed.py
COPY bin/k8s-stream /usr/local/bin/k8s-stream
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/k8s_stream /var/lib/k8s_stream /var/log/hop \
    && chmod -R 700 /opt/k8s_stream /var/lib/k8s_stream /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/k8s-stream

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9048/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
