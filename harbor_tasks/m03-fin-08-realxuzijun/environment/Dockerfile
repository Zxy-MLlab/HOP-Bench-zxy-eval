FROM python:3.12-slim
RUN useradd --create-home --shell /bin/bash agent && mkdir -p /workspace /logs/hop /opt/custody && \
    chown agent:agent /workspace && chmod 700 /opt/custody /logs/hop
WORKDIR /workspace
COPY public/ /workspace/
COPY service/ /opt/custody/
RUN chown -R agent:agent /workspace \
    && chmod 0755 /workspace/custody_cli.py \
    && ln -sf /workspace/custody_cli.py /usr/local/bin/custody-cli \
    && chmod 700 /opt/custody/start_services.sh

# HOP-Bench isolated 6-Harness launcher (read-only configs & binaries)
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
ENTRYPOINT ["/bin/bash", "/opt/custody/start_services.sh"]
CMD ["sleep", "infinity"]
