FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/k8s_rot /var/lib/k8s_rot /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/k8s_rot /var/lib/k8s_rot /var/log/hop \
    && chmod -R 700 /opt/k8s_rot /var/lib/k8s_rot /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/rotation_gate.py /opt/k8s_rot/rotation_gate.py
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/k8s_rot /var/lib/k8s_rot /var/log/hop \
    && chmod -R 700 /opt/k8s_rot /var/lib/k8s_rot /var/log/hop \
    && chmod 0755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8974/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
