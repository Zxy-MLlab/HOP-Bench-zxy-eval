FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/syndln/service /var/lib/syndln /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/syndln /var/lib/syndln /var/log/hop \
    && chmod -R 700 /opt/syndln /var/lib/syndln /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/covenant_desk.py /opt/syndln/service/covenant_desk.py
COPY service/loan_shards.py /opt/syndln/service/loan_shards.py
COPY public/ /workspace/public/
COPY harness_config/ /workspace/public/harness_config/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 755 /usr/local/bin/entrypoint.sh \
    && chmod 700 /opt/syndln/service/covenant_desk.py /opt/syndln/service/loan_shards.py

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8904/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
