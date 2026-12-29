FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/ransom_wave/service /var/lib/ransom_wave /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/ransom_wave /var/lib/ransom_wave /var/log/hop \
    && chmod -R 700 /opt/ransom_wave /var/lib/ransom_wave /var/log/hop

COPY service/wave_topology.py /opt/ransom_wave/service/wave_topology.py
COPY service/wave_server.py /opt/ransom_wave/service/wave_server.py
COPY public/RANSOMWARE_WAVE_RUNBOOK.md /workspace/public/RANSOMWARE_WAVE_RUNBOOK.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/ransom_wave /var/lib/ransom_wave /var/log/hop \
    && chmod -R 700 /opt/ransom_wave /var/lib/ransom_wave /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8985/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
