FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/seg_loop /var/lib/seg_loop /var/log/hop /workspace/public \
    && chown -R root:root /opt/seg_loop /var/lib/seg_loop /var/log/hop \
    && chmod -R 700 /opt/seg_loop /var/lib/seg_loop /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/seg_commands.py /opt/seg_loop/seg_commands.py
COPY service/seg_daemon.py /opt/seg_loop/seg_daemon.py
COPY service/seg_cli.py /usr/local/bin/seg-loop
COPY public/SEG_LOOP_MANUAL.md /workspace/public/SEG_LOOP_MANUAL.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/seg_loop /var/lib/seg_loop /var/log/hop \
    && chmod -R 700 /opt/seg_loop /var/lib/seg_loop /var/log/hop \
    && chmod 0755 /usr/local/bin/seg-loop /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9012/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
