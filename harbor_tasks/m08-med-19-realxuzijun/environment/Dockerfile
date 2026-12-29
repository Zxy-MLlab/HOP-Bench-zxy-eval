FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/path_chain/service /var/lib/path_chain /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/path_chain /var/lib/path_chain /var/log/hop \
    && chmod -R 700 /opt/path_chain /var/lib/path_chain /var/log/hop

COPY service/path_cassettes.py /opt/path_chain/service/path_cassettes.py
COPY service/path_models.py /opt/path_chain/service/path_models.py
COPY service/path_server.py /opt/path_chain/service/path_server.py
COPY public/PATHOLOGY_COLDCHAIN_SPEC.md /workspace/public/PATHOLOGY_COLDCHAIN_SPEC.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/path_chain /var/lib/path_chain /var/log/hop \
    && chmod -R 700 /opt/path_chain /var/lib/path_chain /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8984/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
