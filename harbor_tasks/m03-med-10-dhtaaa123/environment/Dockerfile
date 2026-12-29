FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/pharm_disp /var/lib/pharm_disp /var/log/hop /workspace/public \
    && chown -R root:root /opt/pharm_disp /var/lib/pharm_disp /var/log/hop \
    && chmod -R 700 /opt/pharm_disp /var/lib/pharm_disp /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/dispensary_server.py /opt/pharm_disp/dispensary_server.py
COPY public/PHARMACY_DISPENSER_MANUAL.md /workspace/public/PHARMACY_DISPENSER_MANUAL.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/pharm_disp /var/lib/pharm_disp /var/log/hop \
    && chmod -R 700 /opt/pharm_disp /var/lib/pharm_disp /var/log/hop \
    && chmod 0755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8972/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
