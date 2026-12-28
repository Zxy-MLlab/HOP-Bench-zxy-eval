FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOP_LOG=/logs/hop
RUN useradd --create-home --shell /bin/bash agent \
    && install -d -m 0700 /opt/hop /logs/hop \
    && install -d -o agent -g agent /workspace
COPY service/ /opt/hop/service/
COPY public/tool_contract.json /opt/hop/public/tool_contract.json
COPY public/ /workspace/public/
RUN install -m 0755 /workspace/public/hop_cli.py /usr/local/bin/hop \
    && chmod 0755 /opt/hop/service/start_services.sh
WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=3s --retries=10 CMD ["hop", "ready"]
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep", "infinity"]
