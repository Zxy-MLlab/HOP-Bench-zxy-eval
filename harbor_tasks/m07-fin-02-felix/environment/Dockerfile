FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends curl tmux procps ca-certificates nodejs npm && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 /opt/hop /logs/hop \
    && install -d -o agent -g agent /workspace

# Strictly copy ONLY service/ to root-owned /opt/hop/service and public/ to /workspace/public.
# NEVER COPY tests/ or solution/ into the container image!
COPY service/ /opt/hop/service/
COPY public/tool_contract.json /opt/hop/public/tool_contract.json
COPY public/ /workspace/public/

RUN install -m 0755 /workspace/public/hop_cli.py /usr/local/bin/hop \
    && chmod 0755 /opt/hop/service/start_services.sh

ENV HOP_TASK_ID="m07-fin-02-felix"
ENV HOP_LOG_DIR="/logs/hop"
ENV HOP_SERVICE_URL="http://127.0.0.1:8087"

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=3s --retries=10 CMD ["hop", "ready"]
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep", "infinity"]
