FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOP_TASK_ID="m01-fin-07-fyzev-v3" HOP_LOG_DIR="/logs/hop" CARBON_GIT_URL="http://127.0.0.1:8797"
RUN apt-get update && apt-get install -y --no-install-recommends curl git procps ca-certificates && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 /opt/carbon-git /logs/hop /var/lib/carbon-git \
    && install -d -m 0755 /run/hop-gates \
    && install -d -o agent -g agent /workspace
COPY service/ /opt/carbon-git/service/
COPY public/ /workspace/public/
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN chmod 0755 /opt/carbon-git/service/start_services.sh /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && chown -R agent:agent /workspace \
    && hop-harness --check >/dev/null
WORKDIR /workspace
ENTRYPOINT ["/opt/carbon-git/service/start_services.sh"]
CMD ["sleep", "infinity"]
