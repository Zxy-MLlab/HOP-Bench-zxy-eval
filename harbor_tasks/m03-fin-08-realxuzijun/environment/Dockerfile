FROM python:3.12-slim
RUN useradd --create-home --shell /bin/bash agent && mkdir -p /workspace /logs/hop /opt/archive && \
    chown agent:agent /workspace && chmod 700 /opt/archive /logs/hop
WORKDIR /workspace
COPY public/ /workspace/
COPY service/ /opt/archive/
RUN chown agent:agent /workspace && chmod 700 /opt/archive/start_services.sh
ENTRYPOINT ["/bin/bash", "/opt/archive/start_services.sh"]
CMD ["sleep", "infinity"]
