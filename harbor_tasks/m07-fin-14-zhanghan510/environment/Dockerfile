FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends curl tmux procps ca-certificates nodejs npm && rm -rf /var/lib/apt/lists/*
RUN useradd -m -s /bin/sh agent && install -d -m 700 /opt/hop && install -d -o agent /workspace
COPY service/ /opt/hop/
COPY public/ /workspace/public/
RUN chmod 700 /opt/hop && chmod -R a+rX /workspace/public && chmod 755 /workspace/public/hop && install -m 755 /workspace/public/hop /usr/local/bin/hop && chmod 755 /opt/hop/start_services.sh
WORKDIR /workspace
ENTRYPOINT ["/opt/hop/start_services.sh"]
CMD ["sleep", "infinity"]
