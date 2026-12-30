FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd -m -s /bin/bash agent && useradd -r -s /usr/sbin/nologin records \
 && install -d -m 0700 -o records /var/lib/records \
 && install -d -m 0750 -g records /opt/records \
 && install -d -m 1775 -g agent /workspace
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm tmux && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace
COPY public/ /workspace/archive/
COPY desk.py /usr/local/lib/python3.12/site-packages/desk.py
# Install fresh files so a checkout ACL cannot mask the records group's read access.
COPY service/ /tmp/records-src/
RUN install -o root -g records -m 0640 /tmp/records-src/* /opt/records/ \
 && rm -r /tmp/records-src && runuser -u records -- test -r /opt/records/store.py
RUN chmod 1775 /workspace && chgrp agent /workspace && chmod -R a=rX /workspace/archive \
 && chmod 755 /usr/local/lib/python3.12/site-packages/desk.py \
 && ln -s /usr/local/lib/python3.12/site-packages/desk.py /usr/local/bin/desk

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
ENTRYPOINT ["bash","/opt/records/start.sh"]
CMD ["sleep","infinity"]
