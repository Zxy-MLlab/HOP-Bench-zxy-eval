FROM python:3.12-slim
ENV HOP_LOG=/logs/hop PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOP_TASK_ID="m01-fin-16-kindness-7-v3"
RUN apt-get update && apt-get install -y --no-install-recommends curl procps ca-certificates sqlite3 && rm -rf /var/lib/apt/lists/*
RUN useradd -m -s /bin/bash agent \
    && install -d -m 0700 /opt/hop /logs/hop \
    && install -d -m 0755 /run/hop-gates \
    && install -d -o agent -g agent /workspace
COPY service/ /opt/hop/service/
COPY public/ /workspace/public/
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN ln -sf /workspace/public/hop /usr/local/bin/hop \
    && chmod 0755 /workspace/public/hop /opt/hop/service/start_services.sh /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && chown -R agent:agent /workspace \
    && hop-harness --check >/dev/null
WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=3s CMD ["hop","ready"]
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep","infinity"]
