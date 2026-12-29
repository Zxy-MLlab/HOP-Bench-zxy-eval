FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/vax_loop /var/lib/vax_loop /var/log/hop /workspace/public \
    && chown -R root:root /opt/vax_loop /var/lib/vax_loop /var/log/hop \
    && chmod -R 700 /opt/vax_loop /var/lib/vax_loop /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/vax_daemon.py /opt/vax_loop/vax_daemon.py
COPY service/vax_cli.py /usr/local/bin/vax-loop
COPY public/VAX_COLDCHAIN_GUIDE.md /workspace/public/VAX_COLDCHAIN_GUIDE.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/vax_loop /var/lib/vax_loop /var/log/hop \
    && chmod -R 700 /opt/vax_loop /var/lib/vax_loop /var/log/hop \
    && chmod 0755 /usr/local/bin/vax-loop /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9008/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
