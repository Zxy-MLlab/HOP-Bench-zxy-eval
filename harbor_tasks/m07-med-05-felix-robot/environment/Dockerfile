FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd --create-home --shell /bin/bash agent \
    && useradd --system --no-create-home --shell /bin/bash hopsvc \
    && install -d -o hopsvc -g hopsvc -m 0700 /opt/hop /logs/hop \
    && install -d -o agent -g agent /workspace

COPY service/ /opt/hop/service/
COPY public/tool_contract.json /opt/hop/public/tool_contract.json
COPY public/ /workspace/public/

RUN chown -R hopsvc:hopsvc /opt/hop /logs/hop \
    && chmod -R go-rwx /opt/hop /logs/hop \
    && chown -R agent:agent /workspace \
    && install -m 0755 /workspace/public/hop_cli.py /usr/local/bin/hop \
    && chmod 0755 /opt/hop/service/start_services.sh

ENV HOP_TASK_ID="m07-med-05-felix-robot"
ENV HOP_LOG_DIR="/logs/hop"
ENV HOP_SERVICE_URL="http://127.0.0.1:8087"

WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=3s --retries=10 CMD ["hop", "ready"]
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep", "infinity"]
