FROM python:3.12-slim
ENV HOP_LOG=/logs/hop PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends curl tmux procps ca-certificates nodejs npm && rm -rf /var/lib/apt/lists/*
RUN useradd -m -s /bin/bash agent && install -d -m 0700 /opt/hop /logs/hop && install -d -o agent -g agent /workspace
COPY service/ /opt/hop/service/
COPY public/ /workspace/public/
RUN ln -s /workspace/public/hop /usr/local/bin/hop && chmod -R a+rX /workspace/public && chmod 755 /workspace/public/hop && chmod 755 /opt/hop/service/start_services.sh
WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=3s CMD ["hop","ready"]
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep","infinity"]
