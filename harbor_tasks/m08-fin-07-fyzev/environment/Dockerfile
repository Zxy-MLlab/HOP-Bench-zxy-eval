FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/liq_sweep/service /var/lib/liq_sweep /var/log/hop /workspace/public /workspace/work \
    && chown -R root:root /opt/liq_sweep /var/lib/liq_sweep /var/log/hop \
    && chmod -R 700 /opt/liq_sweep /var/lib/liq_sweep /var/log/hop

COPY service/liq_sweep_daemon.py /opt/liq_sweep/service/liq_sweep_daemon.py
COPY service/liq_sweep_ledger.py /opt/liq_sweep/service/liq_sweep_ledger.py
COPY service/liq_sweep_cli.py /usr/local/bin/liq-sweep
COPY public/ /workspace/public/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/liq_sweep /var/lib/liq_sweep /var/log/hop \
    && chmod -R 700 /opt/liq_sweep /var/lib/liq_sweep /var/log/hop \
    && chmod 755 /usr/local/bin/entrypoint.sh /usr/local/bin/liq-sweep

RUN chown -R agent:agent /workspace

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:8977/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
