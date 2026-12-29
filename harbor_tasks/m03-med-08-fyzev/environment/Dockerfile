FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/ehr_guard /var/lib/ehr_guard /var/log/hop /workspace/public \
    && chown -R root:root /opt/ehr_guard /var/lib/ehr_guard /var/log/hop \
    && chmod -R 700 /opt/ehr_guard /var/lib/ehr_guard /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/ehr_daemon.py /opt/ehr_guard/ehr_daemon.py
COPY cli/ehr-guard /usr/local/bin/ehr-guard
COPY public/EHR_EXPORT_MANUAL.md /workspace/public/EHR_EXPORT_MANUAL.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/ehr_guard /var/lib/ehr_guard /var/log/hop \
    && chmod -R 700 /opt/ehr_guard /var/lib/ehr_guard /var/log/hop \
    && chmod 0755 /usr/local/bin/ehr-guard /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8971/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
