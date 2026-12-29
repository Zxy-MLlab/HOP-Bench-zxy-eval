FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl git jq nodejs npm procps sqlite3 tmux \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/dicompf/service /var/lib/dicompf /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/dicompf /var/lib/dicompf /var/log/hop \
    && chmod -R 700 /opt/dicompf /var/lib/dicompf /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/dicom_gateway.py /opt/dicompf/service/dicom_gateway.py
COPY service/deid_engine.py /opt/dicompf/service/deid_engine.py
COPY service/phi_catalog.py /opt/dicompf/service/phi_catalog.py
COPY public/ /workspace/public/
COPY harness_config/ /workspace/public/harness_config/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chmod 755 /usr/local/bin/entrypoint.sh \
    && chown root:root /opt/dicompf/service/dicom_gateway.py /opt/dicompf/service/deid_engine.py /opt/dicompf/service/phi_catalog.py \
    && chmod 700 /opt/dicompf/service/dicom_gateway.py /opt/dicompf/service/deid_engine.py /opt/dicompf/service/phi_catalog.py

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8906/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
