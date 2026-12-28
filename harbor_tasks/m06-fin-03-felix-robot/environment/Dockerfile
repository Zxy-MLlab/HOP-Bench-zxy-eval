FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y --no-install-recommends curl tmux procps ca-certificates nodejs npm && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 /opt/hop /logs/hop /var/lib/clearing \
    && install -d -o agent -g agent /workspace

COPY service/ /opt/hop/service/
COPY public/ /workspace/public/

RUN chmod 0755 /opt/hop/service/start_services.sh \
    && chown -R agent:agent /workspace

ENV HOP_TASK_ID="m06-fin-03-felix-robot"
ENV HOP_LOG_DIR="/logs/hop"
ENV CLEARING_URL="http://127.0.0.1:8787"

WORKDIR /workspace
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep", "infinity"]
