FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/oncoae/service /var/lib/oncoae /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/oncoae /var/lib/oncoae /var/log/hop \
    && chmod -R 700 /opt/oncoae /var/lib/oncoae /var/log/hop

COPY service/oncology_ae_svc.py /opt/oncoae/service/oncology_ae_svc.py
COPY service/cohort_seed.py /opt/oncoae/service/cohort_seed.py
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 700 /opt/oncoae/service/oncology_ae_svc.py /opt/oncoae/service/cohort_seed.py \
    && chmod 755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8966/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
