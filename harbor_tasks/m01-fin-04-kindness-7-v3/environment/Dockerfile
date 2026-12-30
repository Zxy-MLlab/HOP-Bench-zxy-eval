FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOP_TASK_ID="m01-fin-04-kindness-7-v3" HOP_LOG_DIR="/logs/hop" DISPUTE_URL="http://127.0.0.1:8794"
RUN apt-get update && apt-get install -y --no-install-recommends curl procps ca-certificates sqlite3 && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 /opt/dispute-desk /logs/hop /var/lib/dispute-desk \
    && install -d -m 0755 /run/hop-gates \
    && install -d -o agent -g agent /workspace
COPY service/ /opt/dispute-desk/service/
COPY public/DISPUTE_API.md /workspace/public/DISPUTE_API.md
COPY public/POOL_POLICY.md /workspace/public/POOL_POLICY.md
COPY public/inbox/ /workspace/inbox/
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN chmod 0755 /opt/dispute-desk/service/start_services.sh /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py /workspace/inbox \
    && chmod 0444 /workspace/inbox/refund_batch.csv \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && chown -R agent:agent /workspace/public \
    && hop-harness --check >/dev/null
WORKDIR /workspace
ENTRYPOINT ["/opt/dispute-desk/service/start_services.sh"]
CMD ["sleep", "infinity"]
