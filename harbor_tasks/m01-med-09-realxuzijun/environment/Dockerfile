FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/trial_slot /var/lib/trial_slot /var/log/hop /workspace/public \
    && chown -R root:root /opt/trial_slot /var/lib/trial_slot /var/log/hop \
    && chmod -R 700 /opt/trial_slot /var/lib/trial_slot /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/trial_slot_repo.py /opt/trial_slot/trial_slot_repo.py
COPY service/trial_service.py /opt/trial_slot/trial_service.py
COPY public/TRIAL_ENROLLMENT_MANUAL.md /workspace/public/TRIAL_ENROLLMENT_MANUAL.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/trial_slot /var/lib/trial_slot /var/log/hop \
    && chmod -R 700 /opt/trial_slot /var/lib/trial_slot /var/log/hop \
    && chmod 0755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9009/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
