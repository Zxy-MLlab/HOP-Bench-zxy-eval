FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/organ_loop /var/lib/organ_loop /var/log/hop /workspace/public \
    && chown -R root:root /opt/organ_loop /var/lib/organ_loop /var/log/hop \
    && chmod -R 700 /opt/organ_loop /var/lib/organ_loop /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/organ_daemon.py /opt/organ_loop/organ_daemon.py
COPY service/organ_cli.py /usr/local/bin/organ-loop
COPY public/ORGAN_LOOP_SOP.md /workspace/public/ORGAN_LOOP_SOP.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/organ_loop /var/lib/organ_loop /var/log/hop \
    && chmod -R 700 /opt/organ_loop /var/lib/organ_loop /var/log/hop \
    && chmod 0755 /usr/local/bin/organ-loop /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9006/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
