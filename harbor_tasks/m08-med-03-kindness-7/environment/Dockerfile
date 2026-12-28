FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/sepsis/service /var/lib/sepsis /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/sepsis /var/lib/sepsis /var/log/hop \
    && chmod -R 700 /opt/sepsis /var/lib/sepsis /var/log/hop

COPY service/sepsis_handoff.py /opt/sepsis/service/sepsis_handoff.py
COPY service/sepsis_wards.py /opt/sepsis/service/sepsis_wards.py
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 700 /opt/sepsis/service/sepsis_handoff.py /opt/sepsis/service/sepsis_wards.py \
    && chmod 755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8964/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
