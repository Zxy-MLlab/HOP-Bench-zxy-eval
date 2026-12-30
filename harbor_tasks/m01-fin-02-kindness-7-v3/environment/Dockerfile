FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOP_TASK_ID="m01-fin-02-kindness-7-v3" HOP_LOG_DIR="/logs/hop" WIRE_SOCK="/run/wire-desk/rpc.sock"
RUN apt-get update && apt-get install -y --no-install-recommends curl procps ca-certificates sqlite3 && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 /opt/wire-desk /logs/hop /var/lib/wire-desk \
    && install -d -m 0755 /run/wire-desk /run/hop-gates \
    && install -d -o agent -g agent /workspace
COPY service/ /opt/wire-desk/service/
COPY public/ /workspace/public/
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN chmod 0755 /opt/wire-desk/service/start_services.sh /workspace/public/wire_ctl.py /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /workspace/public/wire_ctl.py /usr/local/bin/wire-ctl \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && chown -R agent:agent /workspace \
    && hop-harness --check >/dev/null
WORKDIR /workspace
ENTRYPOINT ["/opt/wire-desk/service/start_services.sh"]
CMD ["sleep", "infinity"]
