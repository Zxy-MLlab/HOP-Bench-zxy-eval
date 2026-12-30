FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends curl tmux procps ca-certificates && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 /opt/hop /logs/hop /var/lib/idgov \
    && install -d -o agent -g agent /workspace
COPY service/ /opt/hop/service/
COPY public/ /workspace/public/
RUN chmod 0755 /opt/hop/service/start_services.sh && chown -R agent:agent /workspace
ENV HOP_TASK_ID="m01-sec-02-fyzev" HOP_LOG_DIR="/logs/hop" SERVICE_URL="http://127.0.0.1:8821"

RUN install -d -m 0755 /run/hop-gates
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && hop-harness --check >/dev/null

WORKDIR /workspace
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep", "infinity"]
