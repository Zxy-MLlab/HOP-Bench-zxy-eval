FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/nicu_shift/service /var/lib/nicu_shift /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/nicu_shift /var/lib/nicu_shift /var/log/hop \
    && chmod -R 700 /opt/nicu_shift /var/lib/nicu_shift /var/log/hop

COPY service/nicu_bassinets.py /opt/nicu_shift/service/nicu_bassinets.py
COPY service/nicu_daemon.py /opt/nicu_shift/service/nicu_daemon.py
COPY bin/nicu-shift /usr/local/bin/nicu-shift
COPY public/NICU_VENT_MANUAL.md /workspace/public/NICU_VENT_MANUAL.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/nicu_shift /var/lib/nicu_shift /var/log/hop \
    && chmod -R 700 /opt/nicu_shift /var/lib/nicu_shift /var/log/hop \
    && chmod 755 /usr/local/bin/nicu-shift /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8979/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
