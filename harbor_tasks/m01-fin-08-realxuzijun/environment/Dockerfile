FROM python:3.12-slim-bookworm
RUN apt-get -o Acquire::Retries=3 update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends postgresql-15 postgresql-client-15 \
 && rm -rf /var/lib/apt/lists/* \
 && pg_dropcluster --stop 15 main
RUN pip install --no-cache-dir 'psycopg[binary]==3.2.6'

ENV PGDATABASE=desk PGHOST=/var/run/postgresql PYTHONDONTWRITEBYTECODE=1
RUN useradd -m -s /bin/bash agent && install -d -m 1775 -g agent /workspace \
 && install -d -m 750 -g postgres /opt/desk \
 && install -d -m 755 /run/hop-gates
WORKDIR /workspace
COPY public/ /workspace/
COPY --chown=root:postgres service/ /opt/desk/
RUN chmod 1775 /workspace && chgrp agent /workspace \
 && chmod 755 /workspace/archive && chmod 644 /workspace/archive/invoices.csv \
 && chmod 750 /opt/desk /opt/desk/start_services.sh && chmod 640 /opt/desk/*.sql /opt/desk/*.py /opt/desk/*.json
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/desk-harness/
RUN chmod 755 /opt/harness_config /opt/desk-harness \
 && chmod 644 /opt/harness_config/* /opt/desk-harness/* \
 && chmod 755 /opt/desk-harness/launch.py \
 && ln -sf /opt/desk-harness /opt/hop-harness \
 && ln -sf /opt/desk-harness/launch.py /usr/local/bin/desk-harness \
 && ln -sf /opt/desk-harness/launch.py /usr/local/bin/hop-harness \
 && hop-harness --check >/dev/null

# HOP_TERMINAL_ALIAS: hop.yaml terminal tool path resolves for every launcher layout
RUN src=$( [ -f /opt/hop-harness/terminal.py ] && echo /opt/hop-harness || echo /opt/desk-launcher ) \
 && for d in /opt/desk-launcher /opt/desk-harness /opt/hop-harness; do [ -e "$d" ] || ln -s "$src" "$d"; done \
 && test -f /opt/desk-launcher/terminal.py && test -f /opt/desk-harness/terminal.py

ENTRYPOINT ["/opt/desk/start_services.sh"]
CMD ["sleep", "infinity"]
