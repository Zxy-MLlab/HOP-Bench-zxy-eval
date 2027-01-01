FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CURVE_URL=http://127.0.0.1:9115

RUN useradd -m -s /bin/bash agent \
 && install -d -m 0700 -o root -g root /opt/curve-archive /var/lib/curve-archive /var/log/hop \
 && install -d -m 0755 /opt/desk-launcher /opt/desk-harness-config /run/hop-gates /logs/verifier \
 && install -d -m 1775 -o root -g agent /workspace

WORKDIR /workspace

COPY public/ /workspace/public/
COPY cli/curve_cli.py /usr/local/bin/curve-cli
COPY service/ /opt/curve-archive/
COPY launcher/ /opt/desk-launcher/
COPY harness_config/ /opt/desk-harness-config/

RUN chmod 1775 /workspace && chgrp agent /workspace \
 && chmod -R a=rX /workspace/public \
 && chown root:root /usr/local/bin/curve-cli && chmod 0755 /usr/local/bin/curve-cli \
 && chown -R root:root /opt/curve-archive && chmod 0700 /opt/curve-archive \
 && chmod 0600 /opt/curve-archive/* && chmod 0700 /opt/curve-archive/start_services.sh \
 && chmod 0755 /opt/desk-launcher/*.py && chmod 0644 /opt/desk-launcher/*.md \
 && ln -sf /opt/desk-launcher/launch.py /usr/local/bin/desk-harness \
 && ln -sf /opt/desk-launcher/launch.py /usr/local/bin/hop-harness \
 && chmod 0755 /opt/desk-harness-config && chmod 0644 /opt/desk-harness-config/*

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
 && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
 && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

ENTRYPOINT ["/opt/curve-archive/start_services.sh"]
CMD ["sleep", "infinity"]
