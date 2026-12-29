FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/chemo_cont/service /var/lib/chemo_cont /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/chemo_cont /var/lib/chemo_cont /var/log/hop \
    && chmod -R 700 /opt/chemo_cont /var/lib/chemo_cont /var/log/hop

COPY service/chemo_data.py /opt/chemo_cont/service/chemo_data.py
COPY service/chemo_server.py /opt/chemo_cont/service/chemo_server.py
COPY public/ONCOLOGY_INFUSION_GUIDE.md /workspace/public/ONCOLOGY_INFUSION_GUIDE.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/chemo_cont /var/lib/chemo_cont /var/log/hop \
    && chmod -R 700 /opt/chemo_cont /var/lib/chemo_cont /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8980/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
