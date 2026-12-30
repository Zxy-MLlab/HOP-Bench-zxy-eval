FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates curl jq procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash agent \
    && mkdir -p /opt/debt_loop /var/lib/debt_loop /var/log/hop /workspace/public \
    && chown -R root:root /opt/debt_loop /var/lib/debt_loop /var/log/hop \
    && chmod -R 700 /opt/debt_loop /var/lib/debt_loop /var/log/hop

RUN chown -R agent:agent /workspace

COPY service/auction_server.py /opt/debt_loop/auction_server.py
COPY public/AUCTION_DESK_RUNBOOK.md /workspace/public/AUCTION_DESK_RUNBOOK.md
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN chown -R root:root /opt/debt_loop /var/lib/debt_loop /var/log/hop \
    && chmod -R 700 /opt/debt_loop /var/lib/debt_loop /var/log/hop \
    && chmod 0755 /usr/local/bin/entrypoint.sh

RUN chown -R agent:agent /workspace


RUN install -d -m 0755 /run/hop-gates
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && hop-harness --check >/dev/null

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=2s --retries=15 CMD curl -sf http://127.0.0.1:9001/health >/dev/null || exit 1
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
