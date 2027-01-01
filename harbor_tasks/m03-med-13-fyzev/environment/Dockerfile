FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

RUN useradd -m -s /bin/bash agent \
 && install -d -m 0700 -o root -g root /var/lib/emr-wal /var/log/hop /opt/emr-service \
 && install -d -m 1775 -g agent /workspace

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl nodejs npm tmux \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace

COPY public/ /workspace/archive/
COPY bin/emr-cli /usr/local/bin/emr-cli
COPY service/ /opt/emr-service/

RUN chmod 1775 /workspace && chgrp agent /workspace \
 && chmod -R a=rX /workspace/archive \
 && chown root:root /usr/local/bin/emr-cli && chmod 0755 /usr/local/bin/emr-cli \
 && chown -R root:root /opt/emr-service && chmod 0700 /opt/emr-service \
 && chmod 0600 /opt/emr-service/emr_fixture.json \
 && chmod 0700 /opt/emr-service/emr_daemon.py /opt/emr-service/start.sh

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

ENTRYPOINT ["bash", "/opt/emr-service/start.sh"]
CMD ["sleep", "infinity"]
