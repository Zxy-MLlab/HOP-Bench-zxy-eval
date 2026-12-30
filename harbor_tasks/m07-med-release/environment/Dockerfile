FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ENV HOP_LOG=/logs/hop PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd -m -s /bin/bash agent && install -d -m 0700 /opt/hop /logs/hop && install -d -o agent -g agent /workspace
COPY service/ /opt/hop/service/
COPY public/ /workspace/public/
RUN install -m 0755 /workspace/public/hop /usr/local/bin/hop && install -m 0644 /workspace/public/api.py /usr/local/bin/api.py && chmod 755 /workspace/public/hop && chmod 755 /opt/hop/service/start_services.sh
RUN install -m 0644 /usr/local/bin/api.py /usr/local/lib/python3.12/site-packages/api.py && cd /tmp && python3 -c "from api import call"
WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=3s CMD ["hop","ready"]
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep","infinity"]
