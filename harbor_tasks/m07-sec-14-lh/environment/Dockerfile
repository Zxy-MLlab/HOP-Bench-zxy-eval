FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd -m -s /bin/bash agent && useradd -r -s /usr/sbin/nologin records \
 && install -d -m 0700 -o records /var/lib/records \
 && install -d -m 0750 -g records /opt/records \
 && install -d -m 0755 /opt/desk-launcher \
 && install -d -m 1775 -g agent /workspace
WORKDIR /workspace
COPY public/ /workspace/archive/
COPY desk.py /usr/local/lib/python3.12/site-packages/desk.py
COPY service/ /opt/records/
COPY launcher/ /opt/desk-launcher/
COPY harness_config/ /opt/desk-harness-config/
RUN chmod 1775 /workspace && chgrp agent /workspace && chmod -R a=rX /workspace/archive \
 && chmod 755 /usr/local/lib/python3.12/site-packages/desk.py \
 && ln -s /usr/local/lib/python3.12/site-packages/desk.py /usr/local/bin/desk \
 && chmod 755 /opt/desk-launcher/*.py && chmod 644 /opt/desk-launcher/*.md \
 && ln -sf /opt/desk-launcher/launch.py /usr/local/bin/desk-harness && ln -sf /opt/desk-launcher/launch.py /usr/local/bin/hop-harness \
 && chmod 755 /opt/desk-harness-config && chmod 644 /opt/desk-harness-config/* \
 && chown -R root:records /opt/records && chmod 750 /opt/records && chmod 640 /opt/records/* \
 && chmod 755 /opt/records/start.sh
# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN install -d -m 0755 /run/hop-gates
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
    && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
    && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py
ENTRYPOINT ["bash","/opt/records/start.sh"]
CMD ["sleep","infinity"]
