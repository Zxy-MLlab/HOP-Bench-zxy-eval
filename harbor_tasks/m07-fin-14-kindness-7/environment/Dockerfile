FROM python:3.12-slim
ENV HOP_LOG=/logs/hop PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd -m -s /bin/bash agent && install -d -m 0700 /opt/hop /logs/hop && install -d -o agent -g agent /workspace
COPY service/ /opt/hop/service/
COPY public/ /workspace/public/
RUN ln -s /workspace/public/hop /usr/local/bin/hop && chmod 755 /workspace/public/hop && chmod 755 /opt/hop/service/start_services.sh
WORKDIR /workspace
HEALTHCHECK --interval=2s --timeout=3s CMD ["hop","ready"]

# HOP-Bench isolated 4-Harness launcher (read-only configs & binaries)
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN install -d -m 0755 /run/hop-gates \
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \
    && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py
ENTRYPOINT ["/opt/hop/service/start_services.sh"]
CMD ["sleep","infinity"]
