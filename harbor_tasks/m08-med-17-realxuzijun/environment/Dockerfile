FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/dialysis_ro/service /var/lib/dialysis_ro /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/dialysis_ro /var/lib/dialysis_ro /var/log/hop \
    && chmod -R 700 /opt/dialysis_ro /var/lib/dialysis_ro /var/log/hop

COPY service/dialysis_chairs.py /opt/dialysis_ro/service/dialysis_chairs.py
COPY service/dialysis_repo.py /opt/dialysis_ro/service/dialysis_repo.py
COPY service/dialysis_server.py /opt/dialysis_ro/service/dialysis_server.py
COPY public/DIALYSIS_ROSTER_SOP.md /workspace/public/DIALYSIS_ROSTER_SOP.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/dialysis_ro /var/lib/dialysis_ro /var/log/hop \
    && chmod -R 700 /opt/dialysis_ro /var/lib/dialysis_ro /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8982/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
