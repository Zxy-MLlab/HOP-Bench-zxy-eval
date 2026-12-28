FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends curl tmux procps ca-certificates nodejs npm && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash agent && mkdir -p /workspace /logs/hop /opt/archive && \
    chown -R agent:agent /workspace && chmod 700 /opt/archive /logs/hop
WORKDIR /workspace
COPY public/ /workspace/
COPY service/ /opt/archive/
RUN chown -R agent:agent /workspace && chmod -R a+rX /workspace && chmod 700 /opt/archive/start_services.sh
ENTRYPOINT ["/bin/bash", "/opt/archive/start_services.sh"]
CMD ["sleep", "infinity"]
