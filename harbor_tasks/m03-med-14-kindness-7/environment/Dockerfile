FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/geno_broker /var/lib/geno_broker /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/geno_broker /var/lib/geno_broker /var/log/hop \
    && chmod -R 700 /opt/geno_broker /var/lib/geno_broker /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/broker_daemon.py /opt/geno_broker/broker_daemon.py
COPY cli/geno-broker /usr/local/bin/geno-broker
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/geno_broker /var/lib/geno_broker /var/log/hop \
    && chmod -R 700 /opt/geno_broker /var/lib/geno_broker /var/log/hop \
    && chmod 0755 /usr/local/bin/geno-broker /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8973/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
