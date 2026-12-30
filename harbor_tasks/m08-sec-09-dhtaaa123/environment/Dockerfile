FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent

RUN mkdir -p /opt/forensic_coc/service /var/lib/forensic_coc /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/forensic_coc /var/lib/forensic_coc /var/log/hop \
    && chmod -R 700 /opt/forensic_coc /var/lib/forensic_coc /var/log/hop

COPY service/coc_data.py /opt/forensic_coc/service/coc_data.py
COPY service/coc_daemon.py /opt/forensic_coc/service/coc_daemon.py
COPY service/forensic_coc_cli.py /usr/local/bin/forensic-coc
COPY public/FORENSIC_COC_MANUAL.md /workspace/public/FORENSIC_COC_MANUAL.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/forensic_coc /var/lib/forensic_coc /var/log/hop \
    && chmod -R 700 /opt/forensic_coc /var/lib/forensic_coc /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/forensic-coc

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8988/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
